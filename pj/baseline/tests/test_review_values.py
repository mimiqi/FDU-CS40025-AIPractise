import unittest
from dataclasses import replace
from tableqa.review import canonical
from tableqa.xlsxio import Question


class ValueComparisonTests(unittest.TestCase):
    def setUp(self):
        self.q=Question('x','x.png','extract','values',answer_format='json_array')

    def value(self,text):
        return canonical(text,self.q,comparison='values')

    def test_numeric_representations_without_float_rounding(self):
        self.assertEqual(self.value('["24", "−0.0014", "1.23000000000000000001"]'),
                         self.value('[24,-0.0014,1.23000000000000000001]'))
        self.assertNotEqual(canonical('["24"]',self.q),canonical('[24]',self.q))

    def test_order_duplicates_blanks_identifiers_and_booleans_are_preserved(self):
        for left,right in [('[1,2]','[2,1]'),('["房屋","房屋"]','["房屋"]'),
                           ('[""]','[0]'),('["024"]','[24]'),
                           ('["生命科学技术学院"]','["生命科学的技术学院"]')]:
            with self.subTest(left=left):self.assertNotEqual(self.value(left),self.value(right))
        # The submission schema rejects booleans/null rather than treating them
        # as numeric one/zero or an empty string.
        for invalid in ('[true]','[null]'):
            with self.assertRaises(ValueError):self.value(invalid)

    def test_no_automatic_explanation_removal_or_semantic_guess(self):
        q=replace(self.q,answer_format='string')
        self.assertNotEqual(canonical('否',q,comparison='values'),canonical('不包含',q,comparison='values'))
        self.assertNotEqual(canonical('是',q,comparison='values'),canonical('是，但有限制',q,comparison='values'))

    def test_structure_text_and_dimensions_remain_exact(self):
        q=replace(self.q,question_type='structure',answer_format='json')
        a='{"row_count":2,"col_count":1,"cells":[{"text":"24","row":0,"col":0,"rowspan":1,"colspan":1}]}'
        self.assertNotEqual(canonical(a,q,comparison='values'),canonical(a.replace('"24"','"24.0"'),q,comparison='values'))
        self.assertNotEqual(canonical(a,q,comparison='values'),canonical(a.replace('"row_count":2','"row_count":3'),q,comparison='values'))


if __name__=='__main__':unittest.main()
