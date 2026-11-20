"""Original-file crop geometry, thinking requests, blind review and full merge invariants."""
from dataclasses import asdict, replace
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import pymupdf as fitz
from PIL import Image

import manage
from tableqa.cloud import QwenClient, StopRun
from tableqa.documents import prepare_document, image_content
from tableqa.pipeline import Config, fingerprint, run
from tableqa.prompts import prompt_hash_for
from tableqa.review import load_manifest, canonical, evaluate
from tableqa.schema import compact_json
from tableqa.views import validate_plan, render_views
from tableqa.xlsxio import Question, read_rows, write_submission


def response(value):
    return {"choices":[{"finish_reason":"stop","message":{"content":json.dumps(value)}}],
            "usage":{"prompt_tokens":1,"completion_tokens":1,"total_tokens":2},"model":"qwen3.8-flash"}


class Client:
    def __init__(self, values):
        self.values=iter(values); self.request_count=0
        self.usage={"prompt_tokens":0,"completion_tokens":0,"total_tokens":0}
        self.calls=[]
    def complete(self,messages,max_tokens,**kwargs):
        self.request_count+=1
        self.calls.append((messages,kwargs))
        value=next(self.values)
        if isinstance(value,Exception):raise value
        return response(value)


PLAN={"regions":[{"page":1,"bbox":[0,0,500,500],"rotate_clockwise":90}],"global_only":False}


class CropTests(unittest.TestCase):
    def test_rotated_pdf_crop_matches_visible_quadrant_with_cropbox(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            # Blue surrounding page and a red cell at a known position.
            for rotation in (0,90,180,270):
                path=root/f"p{rotation}.pdf"
                with fitz.open() as pdf:
                    p=pdf.new_page(width=400,height=300)
                    p.draw_rect(p.rect,color=None,fill=(0,0,1))
                    p.draw_rect(fitz.Rect(50,60,150,110),color=None,fill=(1,0,0))
                    p.set_cropbox(fitz.Rect(20,30,380,270));p.set_rotation(rotation)
                    pdf.save(path)
                doc=prepare_document(path,root/"pages",dpi=72)
                with fitz.open(path) as pdf:
                    p=pdf[0]
                    box=fitz.Rect(30,30,130,80)*p.rotation_matrix
                    norm=[box.x0/p.rect.width*1000,box.y0/p.rect.height*1000,
                          box.x1/p.rect.width*1000,box.y1/p.rect.height*1000]
                plan=validate_plan({"global_only":False,"regions":[{"page":1,"bbox":norm,"rotate_clockwise":90}]},1)
                result,metadata=render_views(doc,plan,root/f"crop{rotation}",dpi=144)
                with Image.open(result.views[0][1]) as im:
                    r,g,b=im.getpixel((im.width//2,im.height//2))
                    self.assertGreater(r,240);self.assertLess(g,15);self.assertLess(b,15)
                    # Compare the orientation to the independent displayed rectangle.
                    self.assertEqual(im.width>im.height,box.height>box.width)
                self.assertEqual(result.images,doc.images)
                self.assertEqual(metadata[0]["page"],1)
                self.assertEqual(len([c for c in image_content(result,5760000) if c["type"]=="image_url"]),2)

    def test_image_crop_no_upscaling_and_multiframe(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);path=root/"two.tiff"
            Image.new("RGB",(200,100),"red").save(path,save_all=True,append_images=[Image.new("RGB",(200,100),"blue")])
            doc=prepare_document(path,root/"pages")
            plan=validate_plan({"global_only":False,"regions":[{"page":2,"bbox":[0,0,1000,1000],"rotate_clockwise":90}]},2)
            cropped,_=render_views(doc,plan,root/"crop")
            with Image.open(cropped.views[0][1]) as im:
                self.assertEqual(im.size,(100,200))
                self.assertGreater(im.getpixel((50,100))[2],240)

    def test_plan_rejects_bad_geometry_and_empty_silent_crop(self):
        for change in ({"page":0},{"page":2},{"bbox":[0,0,1,1]},
                       {"bbox":[0,0,float('nan'),1000]},{"bbox":[0,0,1001,1000]},
                       {"rotate_clockwise":45},{"rotate_clockwise":True}):
            with self.subTest(change=change),self.assertRaises(ValueError):
                validate_plan({"global_only":False,"regions":[{**PLAN["regions"][0],**change}]},1)
        with self.assertRaises(ValueError):validate_plan({"global_only":False,"regions":[]},1)
        with self.assertRaises(ValueError):validate_plan({"global_only":True,"regions":[]},1)


class FlowTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        Image.new("RGB",(240,160),"white").save(self.root/"table.png")
        self.questions=[Question("1","table.png","extract","提取金额",answer_format="number"),
                        Question("2","table.png","thinking","求差",answer_format="number")]
        self.base=self.root/"baseline.xlsx"
        write_submission(self.base,self.questions,{"1":"10","2":"20"})
        self.config=Config(crop=True,workers=1,repair_attempts=0)
    def execute(self,client,name,**kwargs):
        return run(self.questions,self.root,self.root/name,self.config,client,ids="1",
                   merge_from=self.base,progress=lambda _:None,**kwargs)
    def test_crop_normal_and_recovery_evidence_and_failed_preservation(self):
        client=Client([PLAN,{"answer":""},{"answer":"11"}])
        report=self.execute(client,"crop")
        self.assertEqual(report["statuses"],{"ok":1})
        self.assertEqual(client.calls[0][1]["enable_thinking"],False)
        for messages,_ in client.calls[1:]:
            self.assertEqual(sum(c["type"]=="image_url" for c in messages[0]["content"]),2)
        self.assertTrue(report["merge_check"]["unselected_unchanged"])
        self.assertEqual(read_rows(self.root/"crop/submission.xlsx",{"id","answer"})[1]["answer"],"20")
        failed=self.execute(Client([StopRun("budget")]),"failed")
        self.assertEqual(failed["statuses"],{"failed":1})
        self.assertEqual(failed["results"][0]["submitted_answer"],"10")
    def test_localization_reused_across_thinking_variants_but_answers_not(self):
        shared=self.root/"shared"
        self.execute(Client([PLAN,{"answer":"11"}]),"crop",crop_cache=shared)
        self.config=replace(self.config,enable_thinking=True)
        client=Client([{"answer":"12"}])
        result=self.execute(client,"thinking",crop_cache=shared,cache_from=self.root/"crop")
        self.assertEqual(client.request_count,1)
        self.assertEqual(result["cached_questions"],0)
        self.assertTrue(result["results"][0]["crop"]["localization_cached"])
    def test_default_cache_identity_is_backward_compatible_and_flags_isolate(self):
        doc=prepare_document(self.root/"table.png",self.root/"pages")
        config=Config();values=asdict(config)
        values.pop('pdf_grid')
        values.pop('pdf_bands')
        values.pop('field_prompts')
        values.pop('batch_size')
        values.pop('focused_ocr')
        for k in ('workers','structure_strategy','pdf_text','crop','crop_dpi','crop_max_side','enable_thinking','thinking_budget'):values.pop(k)
        old={"question":asdict(self.questions[0]),"document_sha256":doc.sha256,"render_version":doc.images[0].parent.name,
             "prompt_sha256":prompt_hash_for("extract"),"config":values,"pipeline":3}
        self.assertEqual(fingerprint(self.questions[0],doc,config),hashlib.sha256(compact_json(old).encode()).hexdigest())
        keys={fingerprint(self.questions[0],doc,c) for c in (config,replace(config,crop=True),replace(config,enable_thinking=True),replace(config,crop=True,enable_thinking=True))}
        self.assertEqual(len(keys),4)
    def test_shared_cache_cannot_write_into_snapshot(self):
        folder=self.root/"snapshot";folder.mkdir()
        (folder/"manifest.json").write_text('{"kind":"baseline_snapshot"}')
        with self.assertRaises(ValueError):self.execute(Client([]),"run",crop_cache=folder/"cache",dry_run=True)


class ThinkingTests(unittest.TestCase):
    def test_http_payload_enables_budget_and_localization_override(self):
        bodies=[]
        class Opener:
            def open(self,request,timeout):
                bodies.append(json.loads(request.data))
                return io.BytesIO(json.dumps(response({"answer":"1"})).encode())
        client=QwenClient("test-only-not-a-key","https://dashscope.aliyuncs.com/compatible-mode/v1","qwen3.8-flash",
                          enable_thinking=True,thinking_budget=2048)
        with patch("tableqa.cloud.build_opener",return_value=Opener()):
            client.complete([],128)
            client.complete([],128,enable_thinking=False)
        self.assertTrue(bodies[0]["enable_thinking"])
        self.assertEqual(bodies[0]["thinking_budget"],2048)
        self.assertFalse(bodies[1]["enable_thinking"])
        self.assertNotIn("thinking_budget",bodies[1])


class ReviewTests(unittest.TestCase):
    def test_scoring_missing_run_explains_prerequisites_without_creating_results(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            with self.assertRaisesRegex(ValueError,'review-score.*不会生成'):
                evaluate(manage.ROOT,manage.DATA,manage.ROOT/'review60/labels.astra6.json',
                         root/'review60_crop_dev',reference=root/'review60_control_dev/submission.xlsx',
                         allow_model_labels=True)
            self.assertEqual(list(root.iterdir()),[])

    def test_evaluator_only_uses_confirmed_labels_and_checks_reference_coverage(self):
        manifest,questions=load_manifest(manage.ROOT,manage.DATA)
        rows=[q for q in manifest['questions'] if q['split']=='dev' and q['answer_format']=='number'][:2]
        source=manage.ROOT/'runs/baseline_71_30/submission.xlsx'
        answers={str(r['id']):r['answer'] or '' for r in read_rows(source,{'id','answer'})}
        answers[rows[0]['id']]='123456789123'
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);run_dir=root/'run';run_dir.mkdir()
            write_submission(run_dir/'submission.xlsx',questions,answers)
            report={'selected_ids':[r['id'] for r in rows],
                    'merge_from':{'sha256':manifest['inputs']['baseline_sha256']},
                    'results':[{'id':r['id'],'status':'ok','answer_source':'new'} for r in rows],
                    'api_requests_this_run':0,'usage_this_run':{}}
            (run_dir/'run_report.json').write_text(json.dumps(report),encoding='utf-8')
            label={'selection_sha256':manifest['selection_sha256'],'labels':[
                {'id':rows[0]['id'],'status':'confirmed','answer':'123456789123'},
                {'id':rows[1]['id'],'status':'ambiguous','answer':'bad number is not evaluated'}]}
            label_path=root/'labels.json';label_path.write_text(json.dumps(label),encoding='utf-8')
            with patch('tableqa.review.atomic_json'):
                result=evaluate(manage.ROOT,manage.DATA,label_path,run_dir)
            self.assertEqual(result['evaluated'],1);self.assertEqual(result['after_correct'],1)
            self.assertEqual(result['unlabeled_or_excluded'],1)
            label['labels'][0].update(status='model_generated',generator='gpt-6-astra',confidence='high')
            label_path.write_text(json.dumps(label),encoding='utf-8')
            with patch('tableqa.review.atomic_json'):
                ignored=evaluate(manage.ROOT,manage.DATA,label_path,run_dir)
                machine=evaluate(manage.ROOT,manage.DATA,label_path,run_dir,allow_model_labels=True)
            self.assertEqual(ignored['evaluated'],0)
            self.assertEqual(machine['evaluated'],1)
            self.assertEqual(machine['after_matches'],1)
            self.assertEqual(machine['after_agreement_pct'],100.0)
            self.assertEqual(machine['model_labels_used'],1)
            self.assertEqual(machine['human_confirmed_labels_used'],0)
            self.assertEqual(machine['metric'],'reference_agreement_not_accuracy')
            self.assertNotIn('after_correct',machine)
            self.assertIn('-model-reference.json',machine['report'])
            # Explicit aliases are opt-in, and diagnostic reports cannot overwrite
            # the original strict report. This does not relax submitted answers.
            label['labels'][0].update(answer='987654321',accepted_answers=['123456789123'])
            label_path.write_text(json.dumps(label),encoding='utf-8')
            with patch('tableqa.review.atomic_json'):
                literal=evaluate(manage.ROOT,manage.DATA,label_path,run_dir,allow_model_labels=True)
                values=evaluate(manage.ROOT,manage.DATA,label_path,run_dir,allow_model_labels=True,comparison='values')
            self.assertEqual(literal['after_matches'],0)
            self.assertEqual(values['after_matches'],1)
            self.assertNotEqual(literal['report'],values['report'])
            self.assertIn('-values-',values['report'])
            label['labels'][0]['status']='confirmed'
            label_path.write_text(json.dumps(label),encoding='utf-8')
            ref=root/'reference';ref.mkdir()
            write_submission(ref/'submission.xlsx',questions,answers)
            (ref/'run_report.json').write_text('{"selected_ids":[]}',encoding='utf-8')
            with self.assertRaisesRegex(ValueError,'对照实验没有运行'):
                evaluate(manage.ROOT,manage.DATA,label_path,run_dir,reference=ref/'submission.xlsx')
            label['labels'].append(label['labels'][0]);label_path.write_text(json.dumps(label),encoding='utf-8')
            with self.assertRaisesRegex(ValueError,'未知或重复'):
                evaluate(manage.ROOT,manage.DATA,label_path,run_dir)

    def test_selection_split_duplicate_pages_and_blind_content(self):
        m,_=load_manifest(manage.ROOT,manage.DATA)
        self.assertEqual(len(m["questions"]),60)
        splits={q["file_name"]:q["split"] for q in m["questions"]}
        seen={}
        for name,info in m["documents"].items():
            for sig in info["page_signatures"]:
                self.assertEqual(seen.setdefault(sig,splits[name]),splits[name])
        self.assertTrue(all("answer" not in q for q in m["questions"]))
        for variant,crop,thinking in [('control',False,False),('crop',True,False),('thinking',False,True),('crop-thinking',True,True)]:
            args=manage.upstream_args("round4",["--variant",variant,"--limit","6","--dry-run"])
            self.assertEqual("--crop" in args,crop);self.assertEqual("--enable-thinking" in args,thinking)
            ids=args[args.index("--ids")+1].split(',')
            selected=[q for q in m['questions'] if q['id'] in ids]
            self.assertEqual({q['question_type'] for q in selected},{'extract','thinking','structure'})
            self.assertTrue(any('旋转文字' in q['tags'] for q in selected))
        for flag in ('--ids=1','--pdf-text','--merge-from=x','--crop'):
            with self.assertRaises(ValueError):manage.upstream_args('round4',[flag])
        from tableqa.documents import file_hash
        with patch('tableqa.review.file_hash',side_effect=lambda p:'changed' if p.name=='tests.xlsx' else file_hash(p)):
            with self.assertRaisesRegex(ValueError,'题单或数据修正配置'):
                load_manifest(manage.ROOT,manage.DATA)
    def test_local_numeric_comparison_and_array_order(self):
        q=Question('1','x','extract','',answer_format='number')
        self.assertEqual(canonical(' 4.20 ',q),canonical('4.2',q))
        q=replace(q,answer_format='json_array')
        self.assertNotEqual(canonical('[1,2]',q),canonical('[2,1]',q))


if __name__=='__main__':unittest.main()
