"""Visible SAGE acceptance check: all questions enter actual UI controls."""
import sys,json,tempfile,time,traceback
from pathlib import Path
from unittest.mock import patch
root=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(root/'src'),str(root/'tests'),str(root/'scripts')]
from evaluate_finder import DATA
from test_drive_conversation import scan
from sage.ui.application import SageApplication
from sage.services.conversation import DriveAssistant
from sage.services.local_database import DriveIndex

out=Path(tempfile.gettempdir())/'sage-live-workflow-checks';out.mkdir(exist_ok=True)
sys.stderr=open(out/'live-errors.log','a',encoding='utf-8',buffering=1)
temp=tempfile.TemporaryDirectory();result=scan(DATA,drive='C:')
index=DriveIndex(str(Path(temp.name)/'live.sqlite3'));index.update_scan(result,index_content=False)
with patch.object(SageApplication,'_bring_to_front'):
    app=SageApplication()
app.title('SAGE — Live workflow check · controlled C: scan metadata')
app._result=result;app._assistant.set_result(result)
app._conversation=DriveAssistant(result,index=index)
app._conversation.tools.index=index;app._conversation.index_status='ready'
app.tree_panel.show_result(result);app._conversation.tools.scan_changes=app.tree_panel.changes
app._update_drive_info()
app.assistant_panel.write('SAGE','Live workflow verification uses controlled scan metadata. Capacity is measured from Windows; these file findings are test data, not a C-drive assessment.')
panel=app.assistant_panel;rows=[];active=None;pending=list(sys.argv[1:])
cases=[
 ('general','General knowledge','What is a PDF format? Answer in two sentences.'),
 ('auto_general','Auto','What are file permissions in general? Answer in two sentences.'),
 ('pdfs','Find files','Find PDFs in Pages.'),
 ('next','Auto',None),
 ('folder','Explain / impact','What does program data contain?'),
 ('impact','Auto','What would removing that folder affect?'),
 ('documents','Find files','Find all document types in Work.'),
 ('duplicates','Explain / impact','Are there possible duplicate files in Copies?'),
 ('assess','Auto',None),
 ('broad','Auto','Why might this drive fill up, and what can you establish from this scan?'),
 ('pdf_mixed','Auto','Find PDF files in Work.'),
 ('pptx','Auto','Find PPTX files in Work.'),
 ('images','Auto','Find my pictures in Work.'),
 ('videos','Auto','Find videos in Work.'),
 ('unknown','Auto','Explain missingxyzfolder.'),
 ('shared','Auto','Explain Runner.'),
 ('choose','Auto',None),
 ('typo','Auto','What does prorgam data contain?'),
 ('choose_first','Auto',None),
 ('capacity','Auto','How much free space is on this drive?'),
 ('cancel','General knowledge','Explain how file systems store data, in several paragraphs.'),
 ('after_cancel','General knowledge','What is a filename extension? One sentence.'),
 ('other_drive','Auto','Assess the Z: drive and its storage usage.'),
 ('stale_assessment','Auto',None),
 ('no_scan','Auto',None),
 ('no_scan_general','Auto','What is a file extension? Answer in two sentences.'),
]
if pending:cases=[case for case in cases if case[0] in pending]

def save():
    (out/'live-results.json').write_text(json.dumps(rows,indent=2),encoding='utf-8')

def start():
    global active
    if not cases:
        app.title('SAGE — Live workflow check finished · review results')
        panel.write('SAGE',f"Live checks finished: {sum(not row['failures'] for row in rows)}/{len(rows)} passed. This window remains available for review.")
        (out/'live-complete.json').write_text(json.dumps({'checks':len(rows),'failed':[r['case'] for r in rows if r['failures']]}),encoding='utf-8')
        return
    key,mode,question=cases.pop(0)
    active={'case':key,'question':question,'started':time.monotonic(),'updates':[], 'first_visible':None,'before_history':list(app._conversation.history)}
    try:
        if key=='next':
            panel.question.insert('1.0','unsent draft')
            buttons=panel.reply_actions.winfo_children()
            if not buttons:raise AssertionError('Show more button is missing')
            buttons[0].invoke()
        elif key=='choose_first':
            panel.reply_actions.winfo_children()[0].invoke()
        elif key=='choose':
            active['chosen']=app._conversation._subject_choice[1][1]
            panel.reply_actions.winfo_children()[1].invoke()
        elif key=='stale_assessment':
            app._conversation.tools.scan_changes.stale=True
            panel.assess_button.invoke()
        elif key=='no_scan':
            app._conversation=DriveAssistant(client=app._conversation.client,index=index)
            app._result=None
            panel.assess_button.invoke()
        elif key=='assess':panel.assess_button.invoke()
        else:
            panel.question.delete('1.0','end');panel.question.insert('1.0',question);panel.ask_button.invoke()
        if key=='cancel':app.after(1700,panel.stop_button.invoke)
    except Exception as exc:
        rows.append({'case':key,'failures':[str(exc)]});save();app.after(300,start);return
    app.after(100,observe)

def observe():
    text=panel._reply_buffer
    if text and (not active['updates'] or active['updates'][-1][1]!=len(text)):
        elapsed=round(time.monotonic()-active['started'],3)
        active['updates'].append((elapsed,len(text)))
        if active['first_visible'] is None:active['first_visible']=elapsed
    if app._assistant_busy and time.monotonic()-active['started']<135:
        app.after(100,observe);return
    key=active['case'];a=app._conversation;failures=[]
    def check(condition,message):
        if not condition:failures.append(message)
    reply=panel._reply_buffer
    check(not app._assistant_busy,'UI worker exceeded the check budget')
    check(panel.get_selected_item() is None,'AI changed manual Selected state')
    if key=='other_drive':
        check(a.last_timings.get('status')=='scope_clarification' and 'current scan is C:' in reply,'Assessment switched to an unscanned drive or substituted C:')
        check('Verified findings' not in reply,'Wrong-drive request received current-drive findings')
    elif key=='typo':
        check(a.last_timings.get('status')=='subject_clarification' and 'Did you mean' in reply,'Misspelling did not request confirmation')
    elif key in {'stale_assessment','no_scan'}:
        check(a.last_timings.get('status')=='needs_scan','Invalid scan state was not rejected')
        check(a.last_timings['model_calls']==0,'Invalid scan state used AI')
        check('scan' in reply.casefold(),'Scan-state guidance missing')
    elif key in {'unknown','shared'}:
        check(a.last_timings.get('status')=='subject_clarification','Name clarification failed')
    elif key=='cancel':
        check(reply=='Answer stopped.','Stop did not acknowledge cancellation')
        check(a.history==active['before_history'],'Cancelled request changed conversation history')
    else:
        check(a.last_timings.get('status') in {'model_answer','verified_fact'},'Answer failed: '+str(a.last_timings))
        check(bool(a.history) and a.history[-1]['content']==reply,'Rendered answer differs from stored answer')
    if key=='no_scan_general':
        check(a.last_timings.get('context_mode')=='general' and len(reply)>50,'General knowledge failed without a scan')
        check(a.last_timings['model_calls']==2,'No-scan general made extra model calls')
    if key=='general':
        check(a.last_timings['model_calls']==2,'Auto general made extra AI calls')
        check(len(reply)>50,'General answer is an incomplete label')
    if key=='auto_general':
        check(a.last_timings.get('context_mode')=='general','Auto did not select general knowledge')
        check(a.last_timings['model_calls']==2,'Auto general did not skip planning')
        check('ProgramData' not in reply,'General answer leaked local context')
        check(len(reply)>50,'General answer is an incomplete label')
    if key=='pdfs':
        check('Found 13 matching' in reply and 'Showing 1–8' in reply,'PDF filtering/count/page mismatch')
        check(a.last_timings['model_calls']==2,'Auto Finder made extra AI calls')
    if key=='next':
        check('Showing 9–13' in reply,'Pagination failed')
        check(a.last_timings['model_calls']==0,'Show more used AI')
        check(panel.question.get('1.0','end-1c')=='unsent draft','Pagination consumed draft')
        panel.question.delete('1.0','end')
    if key in {'folder','impact'}:check(a.focus==[r'C:\ProgramData'],'Folder follow-up lost target')
    if key=='pdf_mixed':
        check('Found 1 matching' in reply and 'report.pdf' in reply,'Exact PDF format broadened or lost')
        check('letter.docx' not in reply and 'talk.pptx' not in reply,'PDF search included another format')
    if key=='pptx':check('Found 1 matching' in reply and 'talk.pptx' in reply and 'older.ppt' not in reply,'PPTX search broadened')
    if key=='images':check('photo.jpg' in reply and 'art.png' in reply and 'clip.mp4' not in reply,'Image search failed')
    if key=='videos':check('clip.mp4' in reply and 'film.mkv' in reply and 'photo.jpg' not in reply,'Video search failed')
    if key=='unknown':check(a.last_timings.get('status')=='subject_clarification' and 'missingxyzfolder' in reply,'Unknown subject was not clarified')
    if key=='shared':check('1.' in reply and '2.' in reply and len(panel.reply_actions.winfo_children())==2,'Shared names were not clarified')
    if key=='choose_first':
        check(a.focus==[r'C:\ProgramData'],'Spelling confirmation lost folder target')
        check(a.last_context.get('current_question')=='What does prorgam data contain?','Spelling confirmation consumed the original question')
    if key=='capacity':
        check('Measured now by Windows' in reply and 'Free:' in reply,'Capacity did not use the verified Windows fact')
        check(a.last_timings.get('status')=='verified_fact','Capacity was unnecessarily generated')
    if key=='choose':
        check(a.focus==[active['chosen']],'Numbered choice lost the requested folder')
        check(a.last_timings['model_calls']==1,'Numbered choice repeated planning')
    if key=='documents':
        check(all(name in reply for name in ['talk.pptx','report.pdf','letter.docx','budget.xlsx','notes.txt','book.epub']),'Broad documents omitted a family')
        check('photo.jpg' not in reply,'Documents included an image')
    if key=='duplicates':check('1.' in reply and 'a.zip' in reply and 'b.zip' in reply,'Numbered duplicate groups missing')
    if key=='assess':
        check('Verified findings' in reply and 'Retained scan:' in reply,'Drive evidence missing')
        check(active['first_visible'] is not None and active['first_visible']<3,'Drive evidence did not appear promptly')
    row={k:v for k,v in active.items() if k not in {'started','before_history'}}
    row.update(reply=reply,failures=failures,timings=a.last_timings,focus=a.focus,scope=a.scope,plan=a._interpretation_plan,runtime=a.client.running_model())
    rows.append(row);save()
    if app._assistant_busy:
        panel.write('SAGE','Live check stopped after an unfinished worker.');return
    app.after(350,start)

app.after(2500,start)
try:app.mainloop()
finally:temp.cleanup()
