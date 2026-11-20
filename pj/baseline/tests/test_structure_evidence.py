import copy
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from tableqa.documents import file_hash
from tableqa.xlsxio import Question,write_submission
from tableqa.structure_evidence import check_run
from tableqa.structure_evidence import compare_structure_to_evidence


class StructureEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.expected={'row_count':5,'col_count':2,'cells':[
            {'text':'项目','row':0,'col':0,'rowspan':2,'colspan':1},
            {'text':'金额','row':0,'col':1,'rowspan':2,'colspan':1}]}
        self.evidence={'selection_status':'unique','expected_structure':self.expected}

    def test_valid_json_can_still_omit_internal_footnote(self):
        value=copy.deepcopy(self.expected)
        value['row_count']=4
        result=compare_structure_to_evidence(json.dumps(value),self.evidence)
        self.assertFalse(result['passed'])
        self.assertIn('row_count',result['issues'][0])

    def test_covered_positions_cannot_be_invented_as_blank_cells(self):
        value=copy.deepcopy(self.expected)
        value['cells'][0]['rowspan']=1
        value['cells'].append({'text':'','row':1,'col':0,'rowspan':1,'colspan':1})
        result=compare_structure_to_evidence(json.dumps(value),self.evidence)
        self.assertFalse(result['passed'])
        self.assertEqual(result['span_differences'][0]['position'],(0,0))

    def test_multiple_independent_tables_are_not_auto_selected(self):
        result=compare_structure_to_evidence(json.dumps(self.expected),{'selection_status':'ambiguous'})
        self.assertEqual(result['verdict'],'selection_unresolved')

    def test_matching_source_passes_but_wrong_header_is_rejected(self):
        self.assertTrue(compare_structure_to_evidence(json.dumps(self.expected),self.evidence)['passed'])
        value=copy.deepcopy(self.expected)
        value['cells'][1]['text']='另一表'
        self.assertFalse(compare_structure_to_evidence(json.dumps(value),self.evidence)['passed'])

    def test_source_hash_is_required_and_unreviewed_questions_never_pass(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            source=root/'source.png';source.write_bytes(b'fixed-source-for-hash-test')
            questions=[Question('a','source.png','structure','recover header',answer_format='json'),
                       Question('b','source.png','structure','other table',answer_format='json')]
            write_submission(root/'submission.xlsx',questions,{q.id:json.dumps(self.expected) for q in questions})
            (root/'run_report.json').write_text(json.dumps({'selected_ids':['a','b']}),encoding='utf-8')
            item={**self.evidence,'id':'a','source_file':'source.png','question':'recover header','source_sha256':file_hash(source)}
            evidence=root/'evidence.json'
            evidence.write_text(json.dumps({'schema_version':1,'tables':[item]}),encoding='utf-8')
            result=check_run(questions,root,root,evidence)
            self.assertEqual(result['passed_ids'],['a'])
            self.assertEqual(result['results'][1]['verdict'],'not_reviewed')
            source.write_bytes(b'changed-source')
            with self.assertRaisesRegex(ValueError,'源文件已变化'):check_run(questions,root,root,evidence)


if __name__=='__main__':unittest.main()
