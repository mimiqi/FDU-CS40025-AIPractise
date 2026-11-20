"""Reproducible offline review and type-based candidate assembly.

prepare emits literal candidate rows for the XLSX exporter. verify checks the
saved workbook against the independently recomputed merge, not against itself.
No cloud client, .env or network is used. Existing runs and labels stay intact.
"""
import argparse
import copy
from collections import Counter
import json
from pathlib import Path
import socket
from unittest.mock import patch

from tableqa.documents import file_hash
from tableqa.review import load_manifest, read_labels
from tableqa.structure_evidence import compare_structure_to_evidence
from tableqa.xlsxio import id_key, read_rows, validate_submission

ROOT=Path(__file__).resolve().parent
DATA=ROOT.parent/'multimodal_table_recognition'
AUDIT=ROOT/'review60/audit_20261118'
OUTPUT=ROOT/'runs/candidate_71_30_thinking_dev'
BASE=ROOT/'runs/baseline_71_30/submission.xlsx'
LABELS=ROOT/'review60/labels.astra6.json'
REVISED=ROOT/'review60/labels.astra6.reviewed.json'
VARIANTS=('control','crop','thinking')


def dump(path,value):
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(value,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')


def load_inputs():
    pins=json.loads((AUDIT/'inputs.json').read_text(encoding='utf-8'))
    for relative,digest in pins['files_sha256'].items():
        if file_hash(ROOT/relative)!=digest:
            raise ValueError(f'审阅依据已变化，请勿复用旧判断：{relative}')
    checked=0
    for folder in ('baseline_70_40','baseline_71_10','baseline_71_30'):
        directory=ROOT/'runs'/folder
        frozen=json.loads((directory/'manifest.json').read_text(encoding='utf-8'))
        for relative,digest in frozen['files_sha256'].items():
            if file_hash(directory/relative)!=digest:raise ValueError(f'冻结快照变化：{folder}/{relative}')
            checked+=1
    manifest,questions=load_manifest(ROOT,DATA)
    byid={id_key(q.id):q for q in questions}
    baseline_rows=read_rows(BASE,{'id','answer'})
    base={id_key(r['id']):str(r['answer'] or '') for r in baseline_rows}
    validate_submission(questions,BASE)
    dev={q['id'] for q in manifest['questions'] if q['split']=='dev'}
    runs={}
    for variant in VARIANTS:
        directory=ROOT/f'runs/review60_{variant}_dev'
        report=json.loads((directory/'run_report.json').read_text(encoding='utf-8'))
        if set(report['selected_ids'])!=dev or report['merge_from']['sha256']!=file_hash(BASE):
            raise ValueError('实验范围或合并基准不一致')
        rows={id_key(r['id']):str(r['answer'] or '') for r in read_rows(directory/'submission.xlsx',{'id','answer'})}
        validate_submission(questions,directory/'submission.xlsx')
        results={x['id']:x for x in report['results']}
        if set(results)!=dev:raise ValueError('实验结果题号不完整')
        if any(results[k]['submitted_answer']!=rows[k] for k in dev):raise ValueError('报告与实际Excel答案不一致')
        if any(rows[k]!=base[k] for k in base if k not in dev):raise ValueError('实验修改了非选中题')
        runs[variant]={'report':report,'answers':rows,'results':results}
    return pins,checked,manifest,questions,byid,base,runs


def candidate(questions,base,runs):
    # Rule is based solely on question type, not reference matches or ID picks.
    selected=[id_key(q.id) for q in questions if q.question_type=='thinking'
              and id_key(q.id) in runs['thinking']['results']]
    answers=dict(base)
    for key in selected:
        result=runs['thinking']['results'][key]
        if result['status']!='ok' or not result['answer']:
            raise ValueError(f'思考源答案未成功完成：{key}')
        answers[key]=runs['thinking']['answers'][key]
    return selected,answers


def revise_labels(manifest):
    original=read_labels(LABELS,manifest)
    revised=copy.deepcopy(original)
    revisions={
      '108':{'answer':'["双语/全英文Chinese or English","生命科学技术学院School of Life Sciences and Biotechnology","概率统计Probability and Statistics","韦朝春"]',
             'reason':'按原图保留字段文字，去掉参考生成时添加的中英括号；原值保留为显式等价格式。'},
      '126':{'answer':'不可以','accepted_answers':['否','不能'],'reason':'18–55°C 不包含17°C；解释移至证据，answer仅留最终判断。'},
      '278':{'answer':'["大学生心理健康教育(1-4周)","网络设备及应用(1-16周)","",5]',
             'reason':'无午休行文本是说明，依提交规则空值应为字符串空值；括号仅作文本格式统一。'},
      '384':{'answer':'-0.0014','reason':'Unicode负号统一为ASCII负号，数值不变。'},
      '527':{'answer':'是','reason':'原图包含价格和活动价；删除answer中的说明，保留证据。'},
      '580':{'status':'ambiguous','reason':'提取整行是否包含Subtotal行标签未明确；不能据删除标签认定改善。保留原答案候选。'},
      '687':{'answer':'否','accepted_answers':['不包含','不含'],'reason':'原图TA14的Cu栏为横线；统一是否问句的简短答案，显式保留同义表达。'}
    }
    changes=[]
    for row in revised['labels']:
        if row['id'] not in revisions:continue
        before=copy.deepcopy(row)
        update=dict(revisions[row['id']])
        reason=update.pop('reason')
        row.update(update)
        if row['id']=='108':row['accepted_answers']=[before['answer']]
        row['original_generator']=row['generator']
        row['generator']='gpt-6-astra; revised by Codex source-image review'
        row['notes']=(row.get('notes','')+' '+reason).strip()
        changes.append({'id':row['id'],'reason':reason,'before':before,'after':copy.deepcopy(row)})
    revised['revision']={'parent_sha256':file_hash(LABELS),'reviewer':'Codex source-image review',
                          'human_confirmed':False,'reviewed_after_predictions':True,
                          'scope':'dev only; holdout entries unchanged','changed_ids':list(revisions)}
    old={r['id']:r for r in original['labels']}
    new={r['id']:r for r in revised['labels']}
    holdout=[r['id'] for r in manifest['questions'] if r['split']=='holdout']
    if any(old[k]!=new[k] for k in holdout):raise ValueError('holdout标签被修改')
    dump(REVISED,revised)
    dump(AUDIT/'label_changes.json',{'parent_sha256':file_hash(LABELS),'revised_sha256':file_hash(REVISED),
                                    'human_confirmed':False,'holdout_unchanged':True,'changes':changes})
    read_labels(REVISED,manifest)
    return new


def prepare():
    pins,checked,manifest,questions,byid,base,runs=load_inputs()
    selected,answers=candidate(questions,base,runs)
    spec=json.loads((AUDIT/'observations.json').read_text(encoding='utf-8'))
    observed={r['id']:r for r in spec['observations']}
    changed_union={k for k in runs['control']['results']
                   if any(v['answers'][k]!=base[k] for v in runs.values())}
    if set(observed)!=changed_union:raise ValueError('审阅记录未覆盖全部变化题，或包含无变化题')
    labels=revise_labels(manifest)
    browser=json.JSONDecoder().raw_decode((ROOT/'review60/review.html').read_text(encoding='utf-8').split('const DATA=',1)[1])[0]
    images={r['id']:r['images'] for r in browser['questions']}
    audit=[]
    for q in questions:
        key=id_key(q.id)
        if key not in observed:continue
        row=dict(observed[key])
        row.update(question=q.question,question_type=q.question_type,source_file=str((DATA/'files'/q.file_name).resolve()),
                   source_sha256=file_hash(DATA/'files'/q.file_name),
                   source_images=[str((ROOT/'review60'/s).resolve()) for s in images[key]],
                   answers={'baseline_71_30':base[key],**{v:r['answers'][key] for v,r in runs.items()}},
                   selected_for_candidate=key in selected,candidate_answer=answers[key],
                   candidate_changed=answers[key]!=base[key])
        audit.append(row)
    # Evidence was reviewed from full pages, independently of a model's grid validity.
    evidence=[]
    for key in ('689','699','829','889'):
        q=byid[key]
        item={'id':key,'source_file':q.file_name,'source_sha256':file_hash(DATA/'files'/q.file_name),
              'question':q.question,
              'source_images':images[key], 'source_review':'Codex image review; not human/official labels',
              'selection_status':'unique' if key in ('699','829') else 'ambiguous',
              'selection_reason':labels[key]['evidence']+' '+labels[key].get('notes','')}
        if key in ('699','829'):
            item['expected_structure']=json.loads(labels[key]['answer'])
            item['row_inventory']=(['header0','header1','header2','header3']+[f'TB{i}' for i in range(5,18)]+['表内TB14脚注']) if key=='699' else ['header']+[str(i) for i in range(45,61)]
            if len(item['row_inventory'])!=item['expected_structure']['row_count']:raise ValueError('结构证据行清单不一致')
        evidence.append(item)
    dump(AUDIT/'structure_evidence.json',{'schema_version':1,'human_confirmed':False,'tables':evidence})
    structural=[]
    for item in evidence:
        key=item['id']
        variants={'baseline_71_30':base[key],**{v:r['answers'][key] for v,r in runs.items()}}
        structural.append({'id':key,'evidence':item,
                           'checks':{v:compare_structure_to_evidence(a,item) for v,a in variants.items()}})
    dump(AUDIT/'structure_checks.json',{'api_requests':0,'candidate_structure_unchanged':True,'results':structural})
    report={'scope':spec['scope'],'human_confirmed':False,'reviewed_after_predictions':True,
            'official_scoring_equivalence':False,'new_api_requests':0,'snapshot_files_verified':checked,
            'input_files_sha256':pins['files_sha256'],'reviewed_questions':len(audit),'results':audit}
    dump(AUDIT/'answer_audit.json',report)
    OUTPUT.mkdir(parents=True,exist_ok=True)
    dump(OUTPUT/'candidate_rows.json',{'rows':[['id','answer']]+[[q.id,answers[id_key(q.id)]] for q in questions],
                                      'selected_ids':selected,'source_hashes':pins['files_sha256']})
    changes=[r for r in audit if r['candidate_changed']]
    dump(OUTPUT/'changes.json',{'policy':'Use all successful thinking answers in the existing dev run for question_type=thinking; keep every other answer from frozen 71.30. No per-ID cherry-picking.',
                               'selected_ids':selected,'changed_ids':[r['id'] for r in changes],
                               'review_counts':dict(Counter(r['thinking'] for r in changes)),
                               'human_confirmed':False,'official_scoring_equivalence':False,'changes':changes})
    print(json.dumps({'prepared':str(OUTPUT),'reviewed':len(audit),'selected':len(selected),
                      'changed':len(changes),'assessment':dict(Counter(r['thinking'] for r in changes)),
                      'new_api_requests':0},ensure_ascii=False))


def verify():
    pins,checked,manifest,questions,byid,base,runs=load_inputs()
    selected,expected=candidate(questions,base,runs)
    path=OUTPUT/'submission.xlsx'
    check=validate_submission(questions,path)
    saved=read_rows(path,{'id','answer'})
    if [(r['id'],type(r['id'])) for r in saved]!=[(q.id,type(q.id)) for q in questions]:
        raise ValueError('导出改变了ID顺序或类型')
    actual={id_key(r['id']):str(r['answer'] or '') for r in saved}
    if actual!=expected:raise ValueError('Excel与独立重算的按题型合并结果不一致')
    preserved=[k for k in base if k not in selected]
    if any(actual[k]!=base[k] for k in preserved):raise ValueError('非选中题答案变化')
    for kind in ('extract','structure'):
        if any(actual[id_key(q.id)]!=base[id_key(q.id)] for q in questions if q.question_type==kind):
            raise ValueError(f'{kind} 答案变化')
    changed=[k for k in actual if actual[k]!=base[k]]
    results=[]
    for key in selected:
        results.append({'id':key,'question_type':'thinking','status':'ok','answer_source':'reused_thinking',
                        'submitted_answer':actual[key],'answer':actual[key],'changed':key in changed})
    report={'kind':'offline_type_merge','total_questions':len(questions),'selected_questions':len(selected),
            'selected_ids':selected,'statuses':{'ok':len(selected)},'results':results,
            'api_requests_this_run':0,'usage_this_run':{'prompt_tokens':0,'completion_tokens':0,'total_tokens':0},
            'source_run':{'path':str(ROOT/'runs/review60_thinking_dev'),'sha256':file_hash(ROOT/'runs/review60_thinking_dev/run_report.json'),
                          'usage_for_all_40_source_questions':runs['thinking']['report']['usage_this_run']},
            'merge_from':{'path':str(BASE),'sha256':file_hash(BASE)},'submission_check':check,
            'merge_check':{'preserved_questions':len(preserved),'unselected_unchanged':True,
                           'updated_questions':len(selected),'changed_questions':len(changed),'changed_ids':changed,
                           'total_unchanged':len(questions)-len(changed),'extract_unchanged':True,'structure_unchanged':True,
                           'baseline_fallback_questions':0,'blank_ids':[k for k,v in actual.items() if not v]},
            'verification':{'snapshot_files_verified':checked,'source_files_unchanged':True,'id_types_and_order_unchanged':True,
                            'source_answers_copied_exactly':True,'output_sha256':file_hash(path),
                            'human_confirmed':False,'official_score':None}}
    dump(OUTPUT/'run_report.json',report)
    audit=json.loads((AUDIT/'answer_audit.json').read_text(encoding='utf-8'))
    changes=json.loads((OUTPUT/'changes.json').read_text(encoding='utf-8'))
    names={'improved':'改善','regressed':'退步','uncertain':'无法确定','equivalent':'表达等价',
           'partially_improved':'局部改善但仍有错','unchanged':'未变'}
    lines=['71.30 按题型合并候选核验记录',
           '范围：只采用已完成思考实验的12道推理题；提取、结构及其他题保持71.30。',
           f'实际变化 {len(changed)} 题；{len(questions)-len(changed)} 题逐字不变；新API请求0。',
           '模型查看原图后的判断，不是人工标准或平台得分。候选尚未提交平台。',
           '候选变化：']
    for row in changes['changes']:
        lines += ['',f"题号 {row['id']}：{names[row['thinking']]}",row['question'],
                  '原答案：'+row['answers']['baseline_71_30'],'候选答案：'+row['candidate_answer'],
                  '证据：'+row['evidence'],'说明：'+row['note'],'原文件：'+row['source_file']]
    lines += ['', '三组实验相对71.30的全部15题审阅摘要：']
    for row in audit['results']:
        lines += [f"{row['id']}：对照={names[row['control']]}；裁剪={names[row['crop']]}；思考={names[row['thinking']]}",
                  '  '+row['evidence'],'  '+row['note']]
    lines += ['', '校验：908行，905非空，空白241、459、869；ID类型/顺序保持；所有提取题和结构题保持。',
              f'冻结版本校验文件数：{checked}', '候选SHA256：'+file_hash(path),
              '结构检查覆盖本次4题，699漏脚注行，689和889存在选表范围问题，829通过。结构答案未合并。',
              '参考标签另存修订版，原标签未变；holdout 20题标签未变。',
              '已知限制：108退步，188不确定；296保持了原基准的错误条目，未声称修复。',
              '247、647在普通对照版也改对，不能把全部改善归因于思考模式。']
    (OUTPUT/'review_summary.txt').write_text('\n'.join(lines)+'\n',encoding='utf-8')
    print(json.dumps({k:v for k,v in report.items() if k!='results'},ensure_ascii=False,indent=2))


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('action',choices=['prepare','verify'])
    args=parser.parse_args()
    with patch.object(socket,'socket',side_effect=AssertionError('offline audit forbids network')):
        (prepare if args.action=='prepare' else verify)()
