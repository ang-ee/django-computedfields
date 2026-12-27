from django.test import TestCase

from computedfields.resolver import active_resolver
from ..models import ManagedChild, ManagedParent, SyncedChild, SyncedParent


class TestCustomManagers(TestCase):
    def test_move_from_hidden_parent(self):
        a = ManagedParent.objects.create(hidden=True)
        b = ManagedParent.objects.create()
        child = ManagedChild.objects.create(parent=a)
        child.parent = b
        child.save()
        a.refresh_from_db()
        b.refresh_from_db()
        self.assertEqual((a.children_count, b.children_count), (0, 1))


class TestCustomBaseManager(TestCase):
    """
    With a queryset calling `update_dependent` as base manager
    the bulk actions of related managers are covered as well.
    """
    def setUp(self):
        self.a = SyncedParent.objects.create(name='a')
        self.b = SyncedParent.objects.create(name='b')
        self.child = SyncedChild.objects.create(parent=self.a)

    def assertState(self, a, b, name):
        self.a.refresh_from_db()
        self.b.refresh_from_db()
        self.child.refresh_from_db()
        self.assertEqual((self.a.children_count, self.b.children_count), (a, b))
        self.assertEqual(self.child.parent_name, name)

    def test_related_manager(self):
        self.assertState(1, 0, 'a')
        self.b.children.add(self.child)
        self.assertState(0, 1, 'b')
        self.b.children.remove(self.child)
        self.assertState(0, 0, '')
        self.a.children.set([self.child])
        self.assertState(1, 0, 'a')
        self.a.children.clear()
        self.assertState(0, 0, '')

    def test_parent_changes(self):
        self.a.name = 'x'
        self.a.save()
        self.assertState(1, 0, 'x')
        SyncedParent.objects.get(pk=self.a.pk).delete()
        self.child.refresh_from_db()
        self.assertEqual((self.child.parent, self.child.parent_name), (None, ''))

    def test_bulk_update(self):
        """same with `bulk_update` in the resolver"""
        old = active_resolver.use_fastupdate
        active_resolver.use_fastupdate = False
        try:
            self.test_related_manager()
        finally:
            active_resolver.use_fastupdate = old
