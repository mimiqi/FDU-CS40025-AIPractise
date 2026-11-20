"""Real 60-document inputs, synthetic answers, blocked HTTP. Never produces a submission for use."""
from dataclasses import replace
import json
from pathlib import Path
import tempfile
from unittest.mock import patch

import manage
from tableqa.documents import file_hash
from tableqa.pipeline import Config, atomic_json, run
from tableqa.review import load_manifest, evaluate
from tableqa.schema import compact_json
from tableqa.structure_v2 import PLAN_PROMPT, CELLS_PROMPT
from tableqa.views import LOCATE_PROMPT
from tableqa.xlsxio import id_key, read_rows


class FixtureClient:
    """Deliberately synthetic responses. No local label or predicted answer is evidence."""
    def __init__(self,crop):
        self.request_count=0
        self.usage={"prompt_tokens":0,"completion_tokens":0,"total_tokens":0}
        self.crop=crop
        self.answer_calls_with_crops=0
    def complete(self,messages,max_tokens,**kwargs):
        self.request_count+=1
        content=messages[0]["content"]
        text=content[0]["text"]
        if text.startswith(LOCATE_PROMPT):
            assert kwargs.get("enable_thinking") is False
            value={"global_only":False,"regions":[{"page":1,"bbox":[0,0,1000,1000],"rotate_clockwise":90}]}
        else:
            if self.crop:
                assert any("局部裁剪" in c.get("text","") for c in content)
                self.answer_calls_with_crops+=1
            if text.startswith(PLAN_PROMPT):
                value={"plan":{"header_rows":1,"row_labels":["fixture header"],"column_labels":["fixture column"]}}
            elif text.startswith(CELLS_PROMPT):
                value={"answer":{"cells":[{"text":"OFFLINE FIXTURE","row":0,"col":0,"rowspan":1,"colspan":1}]}}
            else:
                fields=json.loads(text.split("题目数据：\n",1)[1])
                value={"answer":{"number":"314159","string":"OFFLINE FIXTURE","json_array":["OFFLINE FIXTURE"],"json":1}[fields["answer_format"]]}
        return {"model":"offline-fixture-not-inference","choices":[{"finish_reason":"stop","message":{"content":compact_json(value)}}]}


def verify():
    root,data=manage.ROOT,manage.DATA
    manifest,questions=load_manifest(root,data)
    selected_ids=[q["id"] for q in manifest["questions"]]
    source=root/"runs/baseline_71_30/submission.xlsx"
    baseline=read_rows(source,{"id","answer"})
    checks={}
    for snapshot in ("baseline_70_40","baseline_71_10","baseline_71_30"):
        marker=json.loads((root/"runs"/snapshot/"manifest.json").read_text(encoding="utf-8"))
        for name,digest in marker["files_sha256"].items():
            path=root/"runs"/snapshot/name
            assert file_hash(path)==digest,str(path)
            checks[str(path)]=digest
    with tempfile.TemporaryDirectory(prefix="pj-review60-offline-") as tmp, \
            patch("urllib.request.OpenerDirector.open",side_effect=AssertionError("HTTP disabled")):
        temp=Path(tmp)
        config=Config(crop=True,structure_strategy="planned_v2",workers=2)
        smoke_args=manage.upstream_args("round4",["--limit","6"])
        smoke_ids=smoke_args[smoke_args.index("--ids")+1]
        smoke_client=FixtureClient(True)
        smoke=run(questions,data/"files",temp/"smoke",config,smoke_client,ids=smoke_ids,
                  merge_from=source,crop_cache=temp/"locations",progress=lambda _:None)
        full_client=FixtureClient(True)
        full=run(questions,data/"files",temp/"full",config,full_client,ids=",".join(selected_ids),
                 merge_from=source,cache_from=temp/"smoke",crop_cache=temp/"locations",progress=lambda _:None)
        assert smoke["statuses"]=={"ok":6},smoke["statuses"]
        assert full["statuses"]=={"ok":60},[(r['id'],r.get('error')) for r in full['results'] if r['status']!='ok']
        assert full["cached_questions"]==6
        actual=read_rows(temp/"full/submission.xlsx",{"id","answer"})
        assert len(actual)==908 and [r['id'] for r in actual]==[r['id'] for r in baseline]
        preserved=[(a,b) for a,b in zip(actual,baseline) if id_key(a['id']) not in selected_ids]
        assert len(preserved)==848 and all(a==b for a,b in preserved)
        resumed=run(questions,data/"files",temp/"full",config,FixtureClient(True),ids=",".join(selected_ids),
                    merge_from=source,crop_cache=temp/"locations",progress=lambda _:None)
        assert resumed['cached_questions']==60 and resumed['api_requests_this_run']==0
        thinking_client=FixtureClient(False)
        thinking=run(questions,data/"files",temp/"thinking",replace(config,crop=False,enable_thinking=True),thinking_client,
                     ids=",".join(selected_ids),merge_from=source,cache_from=temp/"full",progress=lambda _:None)
        assert thinking['statuses']=={'ok':60} and thinking['cached_questions']==0
        # Synthetic labels exercise scoring; they never enter the real review directory.
        example=next(r for r in full['results'] if r['question_type']=='extract')
        label={'selection_sha256':manifest['selection_sha256'], 'labels':[
            {'id':example['id'],'answer':example['submitted_answer'],'status':'confirmed'},
            {'id':next(q for q in selected_ids if q!=example['id']),'answer':'','status':'pending'}]}
        label_path=temp/'labels.json';atomic_json(label_path,label)
        captured=[]
        # Prevent synthetic evaluation output from being mistaken for human-reviewed results.
        with patch('tableqa.review.atomic_json',side_effect=lambda p,v:captured.append(v)):
            evaluated=evaluate(root,data,label_path,temp/'full',split='all')
        assert evaluated['evaluated']==1 and evaluated['after_correct']==1 and evaluated['unlabeled_or_excluded']==59
        label['selection_sha256']='wrong';atomic_json(label_path,label)
        try:
            evaluate(root,data,label_path,temp/'full')
            raise AssertionError('wrong labels accepted')
        except ValueError:
            pass
        result={'api_calls':0,'model_accuracy_verified':False,'synthetic_answers':True,
                'smoke_ok':6,'full_ok':60,'all_rows':908,'unselected_exactly_unchanged':848,
                'smoke_cache_reused':6,'resume_cache_reused':60,'thinking_answers_reused_from_crop':0,
                'crop_answer_stage_calls_with_views':smoke_client.answer_calls_with_crops+full_client.answer_calls_with_crops,
                'local_evaluation_confirmed_only':True,'protected_files_verified':len(checks)}
    for path,digest in checks.items():
        assert file_hash(Path(path))==digest,path
    load_manifest(root,data)
    atomic_json(root/'runs/offline/round4_verification.json',result)
    print(json.dumps(result,ensure_ascii=False,indent=2))


if __name__=='__main__':verify()
