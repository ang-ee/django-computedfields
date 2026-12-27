import re
from threading import Event, Thread

from django.db import connection, transaction
from django.db.models.signals import post_save
from django.test import TestCase, TransactionTestCase, override_settings, skipUnlessDBFeature
from django.test.utils import CaptureQueriesContext

from computedfields.models import update_dependent
from computedfields.resolver import active_resolver
from ..models import FixtureChild, FixtureParent, ResyncModelA, UAppartment, UPerson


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

    def test_save_keeps_concurrent_update(self):
        parent = FixtureParent.objects.create(name='p')

        def rename():
            instance = FixtureParent.objects.get(pk=parent.pk)
            instance.name = 'x'
            instance.save()
            self.assertEqual(instance.children_count, 1)

        run_overlapping(lambda: FixtureChild.objects.create(name='a', parent=parent), rename)
        parent.refresh_from_db()
        self.assertEqual((parent.name, parent.children_count), ('x', 1))
        self.assertEqual(FixtureChild.objects.get().path, '/x#1/a')

    def test_move_locks_in_pk_order(self):
        # distinct pks to find them in the query
        a = FixtureParent.objects.create(pk=1001, name='a')
        b = FixtureParent.objects.create(pk=1002, name='b')
        child = FixtureChild.objects.create(pk=2001, name='c', parent=a)
        child.parent = b
        with CaptureQueriesContext(connection) as queries:
            child.save()
        table = f'FROM {connection.ops.quote_name(FixtureParent._meta.db_table)}'
        locks = [q['sql'] for q in queries if re.search('FOR (NO KEY )?UPDATE', q['sql']) and table in q['sql']]
        # the first lock contains old and new parent
        self.assertRegex(locks[0], rf'\b{a.pk}\b')
        # the new one is either listed itself (mysql), or pulled by a subquery on the child
        self.assertRegex(locks[0], rf'\b({b.pk}|{child.pk})\b')
        a.refresh_from_db()
        b.refresh_from_db()
        self.assertEqual((a.children_count, b.children_count), (0, 1))

    def test_post_save_runs_unlocked(self):
        parent = FixtureParent.objects.create(name='p')
        states = []

        def handler(**kwargs):
            states.append(connection.in_atomic_block)

        post_save.connect(handler, sender=FixtureParent)
        try:
            parent.save()
        finally:
            post_save.disconnect(handler, sender=FixtureParent)
        self.assertEqual(states, [False])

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

    def test_save_locks_only_if_needed(self):
        def locks(instance, **kwargs):
            with CaptureQueriesContext(connection) as queries:
                instance.save(**kwargs)
            table = f'FROM {connection.ops.quote_name(instance._meta.db_table)}'
            return len([q for q in queries if re.search('FOR (NO KEY )?UPDATE', q['sql']) and table in q['sql']])

        expected = 1 if connection.features.has_select_for_update else 0
        parent = FixtureParent(name='p')
        self.assertEqual(locks(parent), 0)
        self.assertEqual(locks(parent), expected)
        self.assertEqual(locks(parent, update_fields=['name']), 0)
        self.assertEqual(locks(parent, skip_computedfields=True), 0)
        with override_settings(COMPUTEDFIELDS_LOCK_ROWS=False):
            self.assertEqual(locks(parent), 0)
        # no dependencies to other records
        self.assertEqual(locks(ResyncModelA.objects.create()), 0)

    def test_same_relation_is_calculated_once(self):
        parent = FixtureParent.objects.create(name='p')
        child = FixtureChild.objects.create(name='c', parent=parent)
        with CaptureQueriesContext(connection) as queries:
            child.save()
        table = connection.ops.quote_name(FixtureChild._meta.db_table)
        counts = [q for q in queries if q['sql'].startswith('SELECT COUNT(*)') and f'FROM {table}' in q['sql']]
        self.assertEqual(len(counts), 1)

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
