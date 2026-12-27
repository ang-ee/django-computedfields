from django.test import TestCase

from ..models import ManagedChild, ManagedParent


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
