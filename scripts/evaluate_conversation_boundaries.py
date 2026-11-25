"""Real Ollama checks for routing and sequential conversation boundaries.

Uses synthetic scan metadata, never a user's files. Run with --phase routes or
--phase conversations; results include actual plans and response timings.
"""
import argparse
import copy
import json
import ntpath
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'src'),str(ROOT/'tests'),str(ROOT/'scripts')]
from evaluate_finder import DATA,CASES
from test_drive_conversation import scan
from sage.services.conversation import DriveAssistant, classify_request
from sage.services.local_ai import OllamaClient
from sage.services.local_database import DriveIndex

ROUTES=[
    ('What is ProgramData?','assessment',None,'overview'),
    ('what does program data has','assessment',None,'overview'),
    ('what does prorgam data has','assessment',None,'overview'),
    ('Tell me what is inside Project Files.','assessment',None,'overview'),
    ('Describe Work and what it is used for.','assessment',None,'overview'),
    ('What is the Images folder?','assessment',None,'overview'),
    ('What does Documents contain?','assessment',None,'overview'),
    ('Is it safe to remove it?','assessment',None,'advice'),
    ('What would moving it affect?','assessment',None,'advice'),
    ('Can I clear the cache inside ProgramData?','assessment',None,'advice'),
    ('Are there duplicate files in Copies?','assessment',None,'duplicates'),
    ('How much space does ProgramData use?','fact','report_fact','measurement'),
    ('How many files are inside Work?','fact','report_fact','measurement'),
    ('How much free space does this drive have?','fact','report_fact','measurement'),
    ('Find every kind of document in Work.','fact','search_files','search'),
    ('I have a meeting tomorrow and need my slides in Work.','fact','search_files','search'),
    ('Locate photos and video clips in Work.','fact','search_files','search'),
    ('Find Word files and PDFs in Work.','fact','search_files','search'),
    ('Only DOCX files in Work, please.','fact','search_files','search'),
    ('Show the next page.','fact','search_files','search'),
    ('Only ones smaller than 10 KB.','fact','search_files','search'),
    ('Find music instead.','fact','search_files','search'),
    ('Find documents containing quarterly revenue in Work.','fact','search_content','search'),
    ('Find presentations in Work and explain what deleting them would lose.','assessment','search_files','mixed'),
    ('Explain the second result.','assessment',None,'overview'),
    ('What is the difference between a file and a folder?','conversation',None,'conversation'),
]

EXTRA_ROUTES=[
    ('How big is the Videos folder?','fact','report_fact','measurement'),
    ('Show what resides in Downloads.','assessment',None,'overview'),
    ('Bring up every spreadsheet.','fact','search_files','search'),
    ('And only older than two weeks.','fact','search_files','search'),
    ('Will anything stop working if I move that?','assessment',None,'advice'),
    ('Find PDFs and tell me which ones I can remove.','assessment','search_files','mixed'),
    ('Which of these are copies of each other?','assessment',None,'duplicates'),
    ('Can you explain what a PDF file is?','conversation',None,'conversation'),
    ('Does this directory have PDF files?','fact','search_files','search'),
    ('How many PDFs are in Downloads?','fact','search_files','search'),
]
ROUTES.extend(EXTRA_ROUTES)

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--phase',choices=['gate','routes','conversations'],required=True)
    parser.add_argument('--output',required=True)
    parser.add_argument('--only',nargs='*',type=int)
    parser.add_argument('--groups',nargs='*')
    args=parser.parse_args();out=Path(args.output);out.mkdir(parents=True,exist_ok=True)
    records=[]
    def save(row):
        records.append(row);(out/f'{args.phase}.json').write_text(json.dumps(records,ensure_ascii=False,indent=2),encoding='utf-8')
        print(json.dumps({k:row[k] for k in ('case','question','failures','seconds')},ensure_ascii=False),flush=True)
    OllamaClient().warm()
    with tempfile.TemporaryDirectory() as tmp:
        result=scan({**DATA,'ProjectFiles/review.txt':400,'Images/logo.png':40,'Documents/legal.pdf':200,'Videos/movie.mp4':600,'Downloads/invoice.pdf':100,'Downloads/readme.docx':200})
        index=DriveIndex(str(Path(tmp)/'index.sqlite3'));index.update_scan(result,index_content=False)
        def assistant():
            a=DriveAssistant(result,index=index);a.tools.index=index;a.index_status='ready'
            a.evidence._installed_applications=lambda:[]
            return a
        if args.phase=='gate':
            a=assistant()
            context={'history':[{'role':'user','content':'Find PDFs in this drive.'}],
                     'focus':[r'E:\ProgramData'],'last_search':{'lookup':'search_files'},'quote':''}
            for i,(question,intent,lookup,kind) in enumerate(ROUTES):
                if args.only and i not in args.only:continue
                expected='mixed' if kind=='mixed' else 'retrieve' if intent=='fact' else 'explain'
                started=time.monotonic();failures=[];actual=None
                try:
                    actual,_=classify_request(a.client,question,context,120)
                    if actual!=expected:failures.append(f'expected {expected}, got {actual}')
                except Exception as exc:failures.append(str(exc))
                save(dict(case='gate',question=question,failures=failures,seconds=round(time.monotonic()-started,3),
                          expected=expected,actual=actual,metrics=a.client.last_metrics))
        elif args.phase=='routes':
            seed=assistant();seed.ask('Find PDFs in this drive.')
            for i,(question,intent,lookup,kind) in enumerate(ROUTES):
                if args.only and i not in args.only:continue
                a=assistant();a.history=copy.deepcopy(seed.history);a.last_search=copy.deepcopy(seed.last_search)
                a.listed=copy.deepcopy(seed.listed);a._numbered_results=dict(seed._numbered_results)
                a.focus=[r'E:\ProgramData'];a._last_selection=(r'E:\ProgramData',)
                selection=(r'E:\ProgramData',) if i%2 else ()
                started=time.monotonic();failures=[];plan=None
                try:
                    try:plan=a._interpret_question(question,selection,'',120)
                    except ValueError as exc:
                        a._interpretation_repair=str(exc)
                        plan=a._interpret_question(question,selection,'',120)
                    for field,value in [('intent',intent),('lookup',lookup),('response_kind',kind)]:
                        if plan.get(field)!=value:failures.append(f'{field}: expected {value}, got {plan.get(field)}')
                    if 'meeting tomorrow' in question and any(k in plan['args'] for k in ['after_date','before_date','modified_after','modified_before','changed_within_days']):failures.append('invented date filter')
                    if 'every kind' in question and plan['args'].get('category')!='documents':failures.append('broad documents narrowed')
                    exact_matches={
                        14:{'talk.pptx','older.ppt','open.odp','report.pdf','letter.docx','budget.xlsx','notes.txt','book.epub'},
                        15:{'talk.pptx','older.ppt','open.odp'},
                        16:{'photo.jpg','art.png','clip.mp4','film.mkv'},
                        17:{'report.pdf','letter.docx'},18:{'letter.docx'},
                        21:{'voice.wav','song.flac'},23:{'talk.pptx','older.ppt','open.odp'},
                    }
                    if i in exact_matches and plan['lookup']=='search_files':
                        area=plan['scope'] or a.scope or 'E:\\'
                        matches=a._scope_matches(area)
                        if len(matches)!=1:failures.append('search area is not uniquely verified')
                        else:
                            arguments={**copy.deepcopy(plan['args']),'scope':matches[0],'kind':'file','limit':20}
                            items=a.tools.call('search_files',arguments)['items']
                            actual={ntpath.basename(row['path']) for row in items}
                            if actual!=exact_matches[i]:failures.append(f'wrong file set: expected {sorted(exact_matches[i])}, got {sorted(actual)}')
                    if i==19 and (plan['operation']!='next' or plan['scope'] is not None or plan['args']):failures.append('next page changed the saved search')
                    if i==20 and (plan['operation']!='refine' or plan['args'].get('maximum_size')!='<10 KB'):failures.append('size restriction was not a refinement')
                    if i==24 and plan.get('result_number')!=2:failures.append('numbered reference lost')
                except Exception as exc:failures.append(str(exc))
                save(dict(case='routing',question=question,failures=failures,seconds=round(time.monotonic()-started,3),plan=plan,selection=selection,invalid_plan=a._interpretation_plan if failures else None))
        else:
            groups={k:CASES[k] for k in ['meeting','documents','word_family','union','custom','extensionless','size','fullpath','combined','audio','archives','paging','new_search','whole_drive','duplicates','duplicate_files','numbered','mixed','general']}
            groups.update({
                'measurements':[
                    ('How many files are inside Work?', ['17','Work'], ['Found ']),
                    ('How much space does ProgramData use?', ['ProgramData','2.9 KB'], ['Found ']),
                    ('What about its number of files?', ['2'], ['Found ']),
                    ('How many PDFs are in Downloads?', ['Found 1','invoice.pdf'], ['readme.docx']),
                    ('Can you explain what a PDF file is?', ['PDF'], ['ProgramData','invoice.pdf','capacity:'])],
                'deictic_scope':[
                    ('Are there any PDFs in this folder?', ['No matching files','ProgramData'], ['outside.pdf']),
                    ('Find PDFs on the entire drive.', ['outside.pdf','report.pdf'], []),
                    ('Show more.', ['Showing 9'], [])],
                'overview_after_pdf':[
                    ('Find PDFs in Work.', ['report.pdf'], []),
                    ('What does program data contain?', ['ProgramData'], ['Found ','capacity:']),
                    ('What is Project Files?', ['ProjectFiles'], ['Found ','capacity:']),
                    ('What would removing it affect?', ['ProjectFiles'], []),
                    ('Show more of my PDF search.', [], ['Found 15'])],
                'typo_choice':[
                    ('Find videos in Work.', ['clip.mp4'], []),
                    ('What does prorgam data have?', ['Did you mean','1.'], ['Found ','capacity:']),
                    ('1', ['ProgramData'], ['Found ','capacity:']),
                    ('How many files does it have?', ['2'], [])],
                'bare_with_selection':[
                    ('Find PDF files in Work.', ['report.pdf'], []),
                    ('Project Files', ['ProjectFiles'], ['Found ','capacity:']),
                    ('What does this contain?', ['ProjectFiles'], ['Found ','capacity:'])],
            })
            for case,turns in groups.items():
                if args.groups and case not in args.groups:continue
                a=assistant()
                if case=='deictic_scope':a.focus=[r'E:\ProgramData']
                for question,expected,excluded in turns:
                    selection=(r'E:\ProgramData',) if case in {'bare_with_selection','deictic_scope'} else ()
                    chunks=[];resets=[];started=time.monotonic()
                    def reset():chunks.clear();resets.append(True)
                    reply=a.ask(question,selection,on_token=chunks.append,on_reset=reset)
                    failures=[f'missing {x}' for x in expected if x.casefold() not in reply.casefold()]
                    failures += [f'unexpected {x}' for x in excluded if x.casefold() in reply.casefold()]
                    if a.last_timings.get('status') in {'fallback','loading_fallback'}:failures.append('fallback')
                    if case=='duplicate_files' and not any(row['name']=='find_duplicates' for row in a.last_context.get('lookups',[])):failures.append('duplicate detection tool not used')
                    if ''.join(chunks)!=reply:failures.append('stream/final mismatch')
                    if case in {'overview_after_pdf','bare_with_selection'} and ('What ' in question or question=='Project Files') and a.last_timings.get('status')!='model_answer':failures.append('overview did not complete through explanation workflow')
                    save(dict(case=case,question=question,reply=reply,failures=failures,seconds=round(time.monotonic()-started,3),
                              plan=a._interpretation_plan,timings=a.last_timings,focus=a.focus,scope=a.scope,search=a.last_search,
                              chunks=len(chunks),actions=a.reply_actions,context=a.last_context))
    failed=sum(bool(row['failures']) for row in records)
    print(f'{len(records)} real AI checks; {failed} require review.',flush=True)
    return int(bool(failed))

if __name__=='__main__':raise SystemExit(main())
