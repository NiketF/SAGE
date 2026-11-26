"""All model queries below enter SAGE's visible composer and real UI callbacks."""
import sys,json,tempfile,time,threading
from pathlib import Path
from unittest.mock import patch
root=Path(__file__).resolve().parents[1];sys.path[:0]=[str(root/'src'),str(root/'tests'),str(root/'scripts')]
from evaluate_finder import DATA
from test_drive_conversation import scan
from sage.ui.application import SageApplication
from sage.services.conversation import DriveAssistant
from sage.services.local_database import DriveIndex

out=Path(tempfile.mkdtemp(prefix='sage-live-profile-'));out.mkdir(parents=True,exist_ok=True)
sys.stderr=open(out/'live-errors.log','a',encoding='utf-8',buffering=1)
data={**DATA,
 **{f'Config.Msi/PT{i+0x9600:X}.tmp':100000+i*1000 for i in range(13)},
 'Intel/Payload/demo_setup.exe':3000,'Intel/Payload/demo_driver.cab':2000,'Intel/Payload/demo_driver.inf':100,
 'Intel/Logs/demo_install.log':80,'Intel/Logs/demo_extract.log':60,
 'Intel/Notes/demo_license.txt':40,'Intel/Notes/demo_readme.txt':30,
 'Documents/Forecast/accounts.csv':500,'Documents/Operations/procedure.md':400,
 'Windows/WinSxS/sage_demo_component.dll':100,
 **{f'Namespace/{i}/C/placeholder.txt':1 for i in range(25)}}
temp=tempfile.TemporaryDirectory();result=scan(data,drive='C:')
index=DriveIndex(str(Path(temp.name)/'live.sqlite3'));index.update_scan(result,index_content=False)
with index._connect() as conn:
    index._replace_content(conn,r'C:\Documents\Forecast\accounts.csv','Estimates of revenue, costs, expenses and next quarter spending. Cash flow projections for the coming fiscal period.')
    index._replace_content(conn,r'C:\Work\budget.xlsx','This text must not enter semantic descriptions because spreadsheets are outside the approved text-excerpt policy.')
selected=sys.argv[1:]
with patch.object(SageApplication,'_bring_to_front'):
    if selected==['semantic_restart']:
        with patch.object(SageApplication,'_warm_ai'):app=SageApplication()
    else:app=SageApplication()
app.title('SAGE — 4K profile verification · controlled metadata')
app.after(300,lambda:(app.deiconify(),app.state('normal')))
app._result=result;app._assistant.set_result(result)
a=DriveAssistant(result,index=index);app._conversation=a;a.tools.index=index;a.index_status='ready'
original_chat=a.client.chat
def trace_chat(*args,**kwargs):
    reply=original_chat(*args,**kwargs)
    with (out/'model-responses.jsonl').open('a',encoding='utf-8') as stream:
        stream.write(json.dumps({'content':reply.get('content'),'metrics':a.client.last_metrics})+'\n')
    return reply
a.client.chat=trace_chat
# The fixture never reads physical C:\Intel or other real file contents.
a.evidence._read_excerpt=lambda *args,**kwargs:{'status':'not_read','reason':'Controlled metadata fixture; no physical file content reads.'}
app.tree_panel.show_result(result);a.tools.scan_changes=app.tree_panel.changes
app._update_drive_info();panel=app.assistant_panel
panel.write('SAGE','Controlled scan metadata with real local AI and real embeddings. The named files are test data. This does not assess the actual C drive.')
rows=[];active=None;started=time.monotonic()
cases=[
 ('config','whats config.msi'),
 ('named_target','Tell me about the folder called Intel.'),
 ('no_ref','What is this folder?'),
 ('intel','What is Intel?'),('delete_intel','Can I delete it?'),
 ('company','What is Intel Corporation in general, as a company?'),
 ('images_c','How many images are there in C'),('images_fragment','Images files'),
 ('semantic_concept','Find files related to financial planning on the entire drive.'),
 ('semantic_scope','Find files related to financial planning inside Documents.'),
 ('semantic_reference',r'Find files similar to `C:\Documents\Forecast\accounts.csv` on the entire drive.'),
 ('semantic_page',None),
 ('exact_pdf','Find PDF files on the entire drive.'),
 ('program_data','What does program data contain?'),
 ('documents','Find all documents in Work.'),
 ('mixed_media','Find pictures and videos in Work.'),
 ('delete_document',r'Can I delete `C:\Work\letter.docx`? Describe its contents briefly and the impact.'),
 ('local_followup','Explain that more simply, in one sentence.'),
 ('advice_memory',r'Can I delete `C:\Work\letter.docx`?'),
 ('collision','Find images inside the folder named C.'),
 ('ambiguous','What is Runner?'),
 ('numbered_reference','Explain item one.'),
 ('move_source',r'Can I move it to `C:\Other`?'),
 ('move_named',r'Can I move letter.docx to `C:\Other`?'),
 ('budget_guard',None),
 ('semantic_restart',None),
 ]
if selected:cases=[row for row in cases if row[0] in selected]

def save():
    (out/'live-results.json').write_text(json.dumps(rows,indent=2),encoding='utf-8')

def await_index():
    state=a.semantic.state
    (out/'index-state.json').write_text(json.dumps(state),encoding='utf-8')
    if state['state']=='ready':
        with a.semantic.connect() as conn:
            count=conn.execute('SELECT COUNT(*) FROM semantic_vectors').fetchone()[0]
            unsafe=conn.execute('SELECT description FROM semantic_docs WHERE path=?',(r'C:\Work\budget.xlsx',)).fetchone()
        (out/'vector-proof.json').write_text(json.dumps({'vectors':count,'model':a.semantic.client.available(),'forbidden_excerpt_absent':not unsafe or 'This text must not enter' not in unsafe[0]}),encoding='utf-8')
        app.after(500,next_case);return
    if state['state']=='unavailable' or time.monotonic()-started>240:
        (out/'failed.json').write_text(json.dumps(state),encoding='utf-8');return
    app.after(250,await_index)

def next_case():
    global active
    if not cases:
        (out/'complete.json').write_text(json.dumps({'checks':len(rows),'failed':[row['case'] for row in rows if row['failures']]}),encoding='utf-8')
        panel.write('SAGE',f"Speed checks finished: {sum(not r['failures'] for r in rows)}/{len(rows)} passed.")
        return
    key,question=cases.pop(0)
    if key=='budget_guard':
        import copy
        budget=a.client._context_budget();failures=[]
        if budget.tokenizer is None:failures.append('Tokenizer guard is not ready')
        else:
            data=[{'role':'user','content':'sample '*5000}];original=copy.deepcopy(data)
            window,metrics=budget.select(data,None,None,128,4096)
            if window!=8192 or data!=original:failures.append('Larger input was not preserved for 8K')
            try:budget.select([{'role':'user','content':'sample '*16000}],None,None,128,4096)
            except RuntimeError:pass
            else:failures.append('Oversized input was not blocked before model execution')
        rows.append({'case':key,'failures':failures,'guard_ready':budget.tokenizer is not None});save();app.after(200,next_case);return
    if key=='semantic_restart':
        begin_restart();return
    if key=='advice_memory':
        a.focus=[r'C:\Work\letter.docx'];a.tools.focus=list(a.focus)
        a.history=[{'role':'user','content':r'C:\Work\letter.docx is my only copy of a letter required for tomorrow. I still need it.'},
                   {'role':'assistant','content':'Understood. Your stated need is conversation context, not verified file content.'},
                   {'role':'user','content':'What is an image format?'},
                   {'role':'assistant','content':'An image format defines how a picture is stored.'},
                   {'role':'user','content':'Thank you.'},{'role':'assistant','content':'You are welcome.'}]
    if key=='collision':
        a.focus=[r'C:\Work\letter.docx'];a.tools.focus=list(a.focus)
        a.history=[{'role':'user','content':'Can I delete this Word document?'},{'role':'assistant','content':'Deleting the document loses its contents. Remove it only if you no longer need it.'}]
    if key=='no_ref':
        a.focus=[];a.tools.focus=[];a.scope='C:\\';a.history=[];a.last_search=None;a.listed=[]
    if key in {'delete_document','advice_memory'}:
        # Retain stale Finder entries as adversarial context without rerunning
        # the already-passed image query. The explicit document must win.
        a.listed=[{'number':1,'path':r'C:\Work\photo.jpg','kind':'file'},{'number':2,'path':r'C:\Work\art.png','kind':'file'}]
        a._numbered_results={row['number']:row['path'] for row in a.listed}
    if key in {'numbered_reference','move_source'}:
        a.focus=[r'C:\Work\letter.docx'];a.tools.focus=list(a.focus);a.scope=r'C:\\'
        a.listed=[{'number':1,'path':r'C:\Work\photo.jpg','kind':'file'},{'number':2,'path':r'C:\Work\art.png','kind':'file'}]
        a._numbered_results={row['number']:row['path'] for row in a.listed}
        a.history=[{'role':'user','content':r'Tell me about C:\Work\letter.docx.'},{'role':'assistant','content':r'C:\Work\letter.docx is the current document; its contents were not read.'}]
    if key=='local_followup':
        # Recorded conversation state isolates this failed referential turn;
        # no need to rerun the already-passed deletion question as setup.
        a.focus=[r'C:\Work\letter.docx'];a.tools.focus=list(a.focus)
        a.history=[{'role':'user','content':r'Can I delete C:\Work\letter.docx?'},
                   {'role':'assistant','content':r'C:\Work\letter.docx is a Word document. Removing it loses the document. Delete only if you no longer need it.'}]
    active={'case':key,'question':question,'started':time.monotonic(),'updates':[],'first_visible':None}
    if key=='semantic_page':
        buttons=panel.reply_actions.winfo_children()
        if not buttons:
            rows.append({'case':key,'failures':['Semantic Show more button is missing']});save();app.after(300,next_case);return
        panel.question.insert('1.0','unsent draft');buttons[0].invoke()
    else:
        panel.question.delete('1.0','end');panel.question.insert('1.0',question);panel.ask_button.invoke()
    app.after(100,observe)

def begin_restart():
    # Exercise a refresh while a real background embedding batch is in flight.
    entered=threading.Event();release=threading.Event();original=a.semantic.client.embed
    def delayed(texts,**kwargs):
        if not kwargs.get('query') and not entered.is_set():entered.set();release.wait(5)
        return original(texts,**kwargs)
    a.semantic.client.embed=delayed
    with a.semantic.connect() as conn:conn.execute("UPDATE semantic_docs SET fingerprint='controlled-refresh-check'")
    update=a.index.update_scan
    a.index.update_scan=lambda result,**kwargs:update(result,index_content=False,**kwargs)
    previous=a._index_cancel;started=time.monotonic();launched=False
    a.start_semantic_index()
    def poll():
        nonlocal launched
        if entered.is_set() and not launched:
            launched=True;a.start_indexing(build_similarity=True,on_semantic_progress=lambda state:app._events.put(('semantic_progress',app._generation,state)))
        if launched and a.index_status=='ready':release.set()
        finished=launched and a.semantic.state['state']=='ready' and a._semantic_cancel is a._index_cancel and not (a._semantic_thread and a._semantic_thread.is_alive())
        if not finished and time.monotonic()-started<45:app.after(100,poll);return
        release.set()
        rows.append({'case':'semantic_restart','failures':[] if finished and previous.is_set() else ['Automatic semantic index did not resume after refresh'],
                     'seconds':round(time.monotonic()-started,3),'state':dict(a.semantic.state)})
        save();app.after(200,next_case)
    app.after(50,poll)

def finish_control():
    key=active['case'];rows.append({'case':key,'failures':[],'state':dict(a.semantic.state),'paused':a.semantic.paused.is_set()});save();app.after(350,next_case)

def observe():
    text=panel._reply_buffer
    if text and (not active['updates'] or active['updates'][-1][1]!=len(text)):
        elapsed=round(time.monotonic()-active['started'],3);active['updates'].append((elapsed,len(text)))
        if active['first_visible'] is None:active['first_visible']=elapsed
    if app._assistant_busy and time.monotonic()-active['started']<135:app.after(100,observe);return
    key=active['case'];reply=panel._reply_buffer;failures=[]
    def check(condition,message):
        if not condition:failures.append(message)
    check(not app._assistant_busy,'Worker did not finish')
    check(a.last_timings.get('status') in {'model_answer','verified_fact','subject_clarification','scope_clarification'} if key in {'no_ref','collision','ambiguous'} else a.last_timings.get('status') in {'model_answer','verified_fact'},'Reply failed: '+str(a.last_timings))
    check(panel.get_selected_item() is None,'AI changed manual Selected state')
    if key=='advice_memory':
        check(a._interpretation_plan.get('response_kind')=='advice' and a.focus==[r'C:\Work\letter.docx'],'Advice memory test lost its verified target')
        check(any(word in reply.casefold() for word in ('tomorrow','still need','you need','required','only copy')),'Advice discarded earlier user-provided need')
    if key=='numbered_reference':check(a.focus==[r'C:\Work\photo.jpg'],'A real spoken numbered reference was blocked')
    if key in {'move_source','move_named'}:check(a.focus==[r'C:\Work\letter.docx'] and 'mov' in reply.casefold(),'Move destination replaced the current source')
    if key=='named_target':
        check(a.focus==[r'C:\Intel'] and bool(a.last_timings.get('intent_target_reference')),'Intent did not bind the verified primary name reference')
        check(a.last_timings.get('model_calls')==2,'Verified name still needed a separate target-planning call')
    if key=='config':
        check(a.focus==[r'C:\Config.Msi'] and 'Contents of' in reply,'Config.Msi identity or hierarchy failed')
        check('time limit' not in reply and len(reply.split())<160,'Routine explanation timed out or became too long')
        check(a.last_timings.get('model_calls',99)<=3,'Routine explanation entered repeated calls')
    if key=='no_ref':check(not a.focus and (a._subject_choice or any(word in reply.casefold() for word in ('which','name','path','specify','select'))),'Unresolved demonstrative was guessed')
    if key=='collision':check('Which' in reply or len(getattr(a,'_subject_choice',[]) or [])>1,'Folder C was confused with the drive')
    if key=='ambiguous':check(bool(a._subject_choice),'Shared name did not request clarification')
    if key=='intel':
        check(a.focus==[r'C:\Intel'] and r'C:\Intel' in reply,'Scanned Intel folder lost to a company definition')
        check('Intel Corporation' not in reply,'Local overview drifted into a company definition')
        check(not any(word in reply.casefold() for word in ('deleting','deletion','uninstall','removal')),'Overview added unrequested change advice')
    if key=='delete_intel':
        check('Contents of' in reply and all(word in reply for word in ['Payload','Logs','Notes']),'Deletion did not expose actual hierarchy')
        check('uninstall' not in reply.casefold() and 'all traces' not in reply.casefold(),'Unverified Intel data received forced uninstall/traces advice')
    if key=='company':check(a.last_timings.get('context_mode')=='general' and 'Corporation' in reply,'Explicit company question did not remain general')
    if key in {'images_c','images_fragment'}:
        check('Found 2 matching' in reply and 'photo.jpg' in reply and 'art.png' in reply,'Image search/count or drive shorthand failed')
        check('Which item' not in reply and 'Which folder' not in reply,'C was confused with a folder name')
    if key.startswith('semantic_') and key!='semantic_page':
        check(a.last_timings.get('interpreted_lookup')=='semantic_search','Meaning query did not use real semantic retrieval')
        check('Similarity candidates' in reply,'Semantic candidate display is missing')
        if key=='semantic_concept':check(any(row['path']==r'C:\Documents\Forecast\accounts.csv' for row in a.listed[:4]),'Concept search missed the approved-text document')
        if key=='semantic_scope':check(all(row['path'].startswith('C:\\Documents\\') for row in a.listed),'Vector search leaked outside scope')
        if key=='semantic_reference':check(all(row['path']!=r'C:\Documents\Forecast\accounts.csv' for row in a.listed),'Reference file was not excluded')
    if key=='semantic_page':
        check(a.last_timings['model_calls']==0,'Semantic pagination used AI')
        check(panel.question.get('1.0','end-1c')=='unsent draft','Semantic pagination consumed the draft')
        panel.question.delete('1.0','end')
    if key=='exact_pdf':check('Found 15 matching' in reply and all(row['path'].lower().endswith('.pdf') for row in a.listed),'Exact PDF search regressed')
    if key=='program_data':check(a.focus==[r'C:\ProgramData'] and 'Contents of' in reply,'Spaced folder name did not resolve to a local overview')
    if key=='documents':
        check(all(any(row['path'].endswith(name) for row in a.listed) for name in ['talk.pptx','report.pdf','letter.docx','budget.xlsx','notes.txt','book.epub']),'Documents did not include all document families')
        check(all(row['path'].startswith('C:\\Work\\') for row in a.listed),'Document search leaked outside Work')
    if key=='mixed_media':check(len(a.listed)==4 and all(row['path'].lower().endswith(('.jpg','.png','.mp4','.mkv')) for row in a.listed),'Mixed media union failed')
    if key=='delete_document':
        check(a.focus==[r'C:\Work\letter.docx'],'Explicit document was replaced by an earlier result')
        check('Contents of' in reply and all(word not in reply.casefold() for word in ('uninstall','registry','all traces')),'Ordinary document received forced alternative advice')
        prose=reply.split('\n\n',1)[-1]
        check(a._interpretation_plan.get('response_kind')=='advice' and bool(prose.strip()),'Deletion question lost its explanation')
        check(not any(label in prose for label in ('Impact:', 'Conclusion:','Process:','Alternative:')),'Reply still uses fixed advice labels')
        check(any(word in prose.casefold() for word in ('delet','remov','loss','lose')),'Deletion advice did not explain the proposed change')
    if key=='local_followup':check(a.last_timings.get('context_mode')=='local' and a.focus==[r'C:\Work\letter.docx'] and 'cp' not in reply,'Local explanation follow-up lost its referent')
    if key=='delete_system':check('cleanup' in reply.casefold() or 'servicing' in reply.casefold(),'System-managed item lacks its supported alternative')
    row={k:v for k,v in active.items() if k!='started'}
    row.update(reply=reply,failures=failures,timings=a.last_timings,runtime=a.client.running_model(),plan=a._interpretation_plan,focus=a.focus,scope=a.scope,
               advice_basis=a.last_context.get('advice_basis'),semantic=dict(a.semantic.state))
    rows.append(row);save()
    if not app._assistant_busy:app.after(400,next_case)

app.after(1500,lambda:a.start_semantic_index(lambda state:app._events.put(('semantic_progress',app._generation,state))))
app.after(1800,await_index)
try:app.mainloop()
finally:temp.cleanup()
