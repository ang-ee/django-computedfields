from django.test import TestCase

from computedfields.models import preupdate_dependent, update_dependent
from ..models import FixtureChild, FixtureParent


class TestUpdateFieldsAttname(TestCase):
    """Foreign keys can be given as `fk` or `fk_id` in `update_fields`."""
    def setUp(self):
        self.a = FixtureParent.objects.create(name='a')
        self.b = FixtureParent.objects.create(name='b')
        self.child = FixtureChild.objects.create(name='c', parent=self.a)

    def assertMoved(self):
        self.a.refresh_from_db()
        self.b.refresh_from_db()
        self.child.refresh_from_db()
        self.assertEqual((self.a.children_count, self.b.children_count), (0, 1))
        self.assertEqual(self.child.path, '/b#1/c')

    def test_save(self):
        self.child.parent_id = self.b.pk
        self.child.save(update_fields=['parent_id'])
        self.assertMoved()

    def test_update_dependent(self):
        children = FixtureChild.objects.filter(pk=self.child.pk)
        old = preupdate_dependent(children, update_fields=['parent_id'])
        children.update(parent_id=self.b.pk)
        update_dependent(children, update_fields=['parent_id'], old=old)
        self.assertMoved()
