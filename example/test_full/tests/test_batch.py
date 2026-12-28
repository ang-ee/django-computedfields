from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from computedfields.models import compute, update_dependent
from computedfields.resolver import active_resolver
from ..models import BatchChild, BatchParent


class TestBatch(TestCase):
    def setUp(self):
        self.parents = [BatchParent.objects.create(name=str(i)) for i in range(5)]
        # the last parent has no children
        BatchChild.objects.bulk_create(
            BatchChild(parent=parent, value=i + 1) for i, parent in enumerate(self.parents[:-1]) for _ in range(2))

    def values(self):
        return list(BatchParent.objects.order_by('pk').values_list('total', 'label'))

    expected = [(2, '0:2'), (4, '1:4'), (6, '2:6'), (8, '3:8'), (0, '4:0')]

    def test_new_record_gets_default(self):
        self.assertEqual(self.values(), [(0, f'{i}:0') for i in range(5)])

    def test_single_query(self):
        with CaptureQueriesContext(connection) as queries:
            update_dependent(BatchChild.objects.all())
        self.assertEqual(self.values(), self.expected)
        self.assertEqual(len([q for q in queries if 'SUM(' in q['sql']]), 1)

    def test_missing_pk_resets_to_default(self):
        BatchParent.objects.update(total=99)
        update_dependent(BatchParent.objects.all())
        self.assertEqual(self.values(), self.expected)

    def test_respects_sizes(self):
        updates = []
        update = active_resolver._update

        def record(queryset, change, fields):
            updates.append(len(change))
            return update(queryset, change, fields)

        with patch.object(active_resolver, '_batchsize', 2), patch.object(active_resolver, '_update', record):
            with CaptureQueriesContext(connection) as queries:
                update_dependent(BatchChild.objects.all(), querysize=3)
        self.assertEqual(self.values(), self.expected)
        self.assertEqual(updates, [2, 2])
        # 4 parents in slices of 3
        self.assertEqual(len([q for q in queries if 'SUM(' in q['sql']]), 2)

    def test_single_instance(self):
        update_dependent(BatchChild.objects.all())
        parent = self.parents[0]
        BatchChild.objects.create(parent=parent, value=5)
        parent.refresh_from_db()
        self.assertEqual((parent.total, parent.label), (7, '0:7'))
        parent.total = 0
        parent.name = 'x'
        self.assertEqual(compute(parent, 'total'), 7)
        self.assertEqual(compute(parent, 'label'), 'x:7')
        parent.save()
        parent.refresh_from_db()
        self.assertEqual((parent.total, parent.label), (7, 'x:7'))

    def test_checkdata(self):
        update_dependent(BatchChild.objects.all())
        call_command('checkdata', 'test_full.BatchParent', stdout=StringIO())
