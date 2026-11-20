"""Offline structure checks against separately reviewed, source-bound evidence.

This is a diagnostic, not an OCR system or an official scorer. A valid grid
cannot establish that the correct table, dimensions or spans were read.
"""
import json
from pathlib import Path
import unicodedata
from .schema import validate_structure
from .documents import file_hash
from .xlsxio import id_key, read_rows, validate_submission


def compare_structure_to_evidence(answer, evidence):
    if evidence.get('selection_status') != 'unique':
        return {'verdict':'selection_unresolved', 'passed':False,
                'issues':['题目不能唯一对应一个独立表，不能凭格式通过选择答案']}
    expected=validate_structure(evidence['expected_structure'])
    try:
        actual=validate_structure(json.loads(answer))
    except (ValueError, TypeError) as exc:
        return {'verdict':'invalid_structure','passed':False,'issues':[str(exc)]}
    issues=[]
    for key in ('row_count','col_count'):
        if actual[key]!=expected[key]:
            issues.append(f'{key}: 输出{actual[key]}，原图核验{expected[key]}')
    reference={(c['row'],c['col']):c for c in expected['cells']}
    submitted={(c['row'],c['col']):c for c in actual['cells']}
    missing=sorted(reference.keys()-submitted.keys())
    extra=sorted(submitted.keys()-reference.keys())
    if missing:issues.append(f'缺少真实单元格左上角: {missing}')
    if extra:issues.append(f'多出单元格或覆盖位置占位格: {extra}')
    spans=[]
    texts=[]
    def text(x):return ''.join(unicodedata.normalize('NFKC',x).split())
    for position in sorted(reference.keys() & submitted.keys()):
        old,new=reference[position],submitted[position]
        if (old['rowspan'],old['colspan'])!=(new['rowspan'],new['colspan']):
            spans.append({'position':position,'expected':[old['rowspan'],old['colspan']],
                          'actual':[new['rowspan'],new['colspan']]})
        if text(old['text'])!=text(new['text']):
            texts.append({'position':position,'expected':old['text'],'actual':new['text']})
    if spans:issues.append('合并范围与原图不一致')
    if texts:issues.append('单元格文本或所属表头与原图不一致')
    return {'verdict':'matches_reviewed_source' if not issues else 'source_mismatch',
            'passed':not issues,'issues':issues,'span_differences':spans,'text_differences':texts,
            'official_scoring_equivalence':False}


def check_run(questions, files_dir, run_dir, evidence_path):
    """Unknown or ambiguous evidence never grants approval; all reads are local."""
    questions_by_id={id_key(q.id):q for q in questions}
    evidence_path,run_dir=Path(evidence_path),Path(run_dir)
    payload=json.loads(evidence_path.read_text(encoding='utf-8'))
    if payload.get('schema_version')!=1:raise ValueError('不支持的结构证据版本')
    entries=payload.get('tables',[])
    evidence={r['id']:r for r in entries}
    if len(entries)!=len(evidence):raise ValueError('结构证据有重复题号')
    for key,row in evidence.items():
        q=questions_by_id.get(key)
        if (q is None or q.question_type!='structure' or row['source_file']!=q.file_name
                or row.get('question')!=q.question):raise ValueError('结构证据与题目或源文件不匹配')
        if file_hash(Path(files_dir)/q.file_name)!=row['source_sha256']:
            raise ValueError(f'结构证据源文件已变化：{q.file_name}')
    report=json.loads((run_dir/'run_report.json').read_text(encoding='utf-8'))
    validate_submission(questions,run_dir/'submission.xlsx')
    answers={id_key(r['id']):str(r['answer'] or '') for r in read_rows(run_dir/'submission.xlsx',{'id','answer'})}
    results=[]
    for key in report['selected_ids']:
        q=questions_by_id[key]
        if q.question_type!='structure':continue
        verdict=(compare_structure_to_evidence(answers[key],evidence[key]) if key in evidence else
                 {'verdict':'not_reviewed','passed':False,'issues':['没有匹配原图的独立核验证据']})
        results.append({'id':key,**verdict})
    return {'new_api_requests':0,'official_scoring_equivalence':False,'human_confirmed':False,
            'run_report_sha256':file_hash(run_dir/'run_report.json'),
            'submission_sha256':file_hash(run_dir/'submission.xlsx'),
            'evidence_sha256':file_hash(evidence_path),'checked':len(results),
            'passed_ids':[r['id'] for r in results if r['passed']],
            'not_passed_ids':[r['id'] for r in results if not r['passed']], 'results':results}


def main(root,data,argv):
    import argparse
    from .review import load_manifest
    from .pipeline import atomic_json
    parser=argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument('--run',type=Path,required=True)
    parser.add_argument('--evidence',type=Path,required=True)
    args=parser.parse_args(argv)
    _,questions=load_manifest(root,data)
    result=check_run(questions,data/'files',args.run,args.evidence)
    output=root/'review60/reports'/f'{args.run.name}-structure-source-check-{result["evidence_sha256"][:10]}.json'
    atomic_json(output,result)
    print(json.dumps({**{k:v for k,v in result.items() if k!='results'},'report':str(output)},ensure_ascii=False,indent=2))
    return 0
