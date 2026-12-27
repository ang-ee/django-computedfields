import re
from threading import Event, Thread

from django.db import connection, transaction
from django.test import TestCase, TransactionTestCase, override_settings, skipUnlessDBFeature
from django.test.utils import CaptureQueriesContext

from computedfields.models import update_dependent
from computedfields.resolver import active_resolver
from ..models import FixtureChild, FixtureParent, UAppartment, UPerson


def run_overlapping(first, second):
    """
    Run both functions in concurrent transactions. `second` starts after `first` did its changes,
    but before they get committed.
    """
    changed = Event()
    finished = Event()
    errors = []

    def run(func, before, after):
        try:
            before()
            with transaction.atomic():
                func()
                after()
        except Exception as exc:
            errors.append(exc)
        finally:
            changed.set()
            connection.close()

    def wait_for_second():
        changed.set()
        # times out, if second has to wait for the commit
        finished.wait(0.3)

    threads = [
        Thread(target=run, args=(first, lambda: None, wait_for_second)),
        Thread(target=run, args=(second, changed.wait, finished.set))
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    if errors:
        raise errors[0]


@skipUnlessDBFeature('has_select_for_update')
class TestLockRowsConcurrent(TransactionTestCase):
    def test_no_lost_update(self):
        parent = FixtureParent.objects.create(name='p')
        run_overlapping(
            lambda: FixtureChild.objects.create(name='a', parent=parent),
            lambda: FixtureChild.objects.create(name='b', parent=parent)
        )
        parent.refresh_from_db()
        self.assertEqual(parent.children_count, 2)
        self.assertEqual(
            list(FixtureChild.objects.order_by('name').values_list('path', flat=True)),
            ['/p#2/a', '/p#2/b']
        )

    def test_select_related_is_fresh(self):
        field = UPerson._meta.get_field('address')
        old = field._computed['select_related']
        field._computed['select_related'] = ['appartment']
        try:
            appartment = UAppartment.objects.create(street='Old', number=1)
            person = UPerson.objects.create(appartment=appartment)

            def rename():
                appartment.street = 'New'
                appartment.save()

            run_overlapping(
                rename,
                lambda: update_dependent(UPerson.objects.filter(pk=person.pk))
            )
        finally:
            field._computed['select_related'] = old
        person.refresh_from_db()
        self.assertEqual(person.address, 'App #1, New')


class TestLockRows(TestCase):
    def locking_queries(self):
        parent = FixtureParent.objects.create(name='p')
        with CaptureQueriesContext(connection) as queries:
            FixtureChild.objects.create(name='a', parent=parent)
        parent.refresh_from_db()
        self.assertEqual(parent.children_count, 1)
        return [q['sql'] for q in queries if re.search('FOR (NO KEY )?UPDATE', q['sql'])]

    @skipUnlessDBFeature('has_select_for_update')
    def test_enabled(self):
        self.assertTrue(self.locking_queries())

    @override_settings(COMPUTEDFIELDS_LOCK_ROWS=False)
    def test_disabled(self):
        self.assertEqual(self.locking_queries(), [])

    def test_sliced_and_union(self):
        pks = [FixtureParent.objects.create(name=str(i)).pk for i in range(4)]
        FixtureParent.objects.update(children_count=99)
        rows = FixtureParent.objects.order_by('pk')
        update_dependent(rows[:2])
        self.assertEqual(list(rows.values_list('children_count', flat=True)), [0, 0, 99, 99])
        # the resolver creates unions itself for multiple dependencies
        active_resolver.bulk_updater(
            rows.filter(pk=pks[2]).order_by().union(rows.filter(pk=pks[3]).order_by()))
        self.assertEqual(list(rows.values_list('children_count', flat=True)), [0, 0, 0, 0])
