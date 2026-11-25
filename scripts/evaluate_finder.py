"""Live local-model Finder and conversation checks on synthetic records only."""
import argparse
import json
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'src'),str(ROOT/'tests')]
from test_drive_conversation import scan
from sage.services.conversation import DriveAssistant
from sage.services.local_database import DriveIndex
from sage.services.local_ai import OllamaClient

DATA={
    'Work/talk.pptx':30000,'Work/older.ppt':20000,'Work/open.odp':10000,
    'Work/report.pdf':5000,'Work/letter.docx':4000,'Work/budget.xlsx':3000,
    'Work/notes.txt':2000,'Work/book.epub':1000,'Work/photo.jpg':900,
    'Work/art.png':800,'Work/clip.mp4':700,'Work/film.mkv':600,'Work/voice.wav':500,
    'Work/song.flac':400,'Work/backup.7z':300,'Work/model.blend':200,'Work/README':100,
    'Other/outside.pdf':999999,'Other/outside.pptx':999999,
    'Runner/config.json':250,'Other/Runner/notes.txt':260,
    'ProgramData/App/settings.json':1000,'ProgramData/App/Cache/cache.bin':2000,
    **{f'Pages/{i:02}.pdf':100+i for i in range(13)},
    'Copies/a.zip':12345,'Copies/b.zip':12345,
}
# Each conversation has its own assistant; the model and all retrieval are real.
CASES={
    'meeting':[('Hey, I have a meeting tomorrow and need to find the PPT files I created somewhere in Work.', ['talk.pptx','older.ppt'], ['report.pdf','outside.pptx'])],
    'documents':[('Find all my documenst in Work.', ['talk.pptx','report.pdf','letter.docx','budget.xlsx','notes.txt','book.epub'], ['photo.jpg','outside.pdf'])],
    'images':[('Where are my pictures in Work?', ['photo.jpg','art.png'], ['clip.mp4'])],
    'videos':[('Locate the videos inside Work.', ['clip.mp4','film.mkv'], ['photo.jpg'])],
    'audio':[('I need the audio recordings in Work.', ['voice.wav','song.flac'], ['clip.mp4'])],
    'archives':[('Find compressed archives in Work.', ['backup.7z'], ['letter.docx'])],
    'combined':[('Find pictures and videos in Work.', ['photo.jpg','art.png','clip.mp4','film.mkv'], ['report.pdf'])],
    'custom':[('Find .blend files in Work.', ['model.blend'], ['talk.pptx'])],
    'extensionless':[('Find files with no extension in Work.', ['README'], ['report.pdf'])],
    'union':[('List PDF and DOCX files in Work.', ['report.pdf','letter.docx'], ['talk.pptx'])],
    'fullpath':[(r'Find PDFs inside E:\Work.', ['report.pdf'], ['outside.pdf'])],
    'size':[('Find presentations in Work larger than 25 KB.', ['talk.pptx'], ['older.ppt'])],
    'paging':[('Show the 3 largest PDF files in Pages.', ['12.pdf','11.pdf','10.pdf'], []),
              ('Show more.', ['09.pdf','08.pdf','07.pdf'], ['12.pdf']),
              ('Only files smaller than 105 B.', ['04.pdf','03.pdf','02.pdf'], ['09.pdf'])],
    'new_search':[('Find PDFs smaller than 10 KB in Work.', ['report.pdf'], []),
                  ('Find videos instead.', ['clip.mp4','film.mkv'], ['report.pdf'])],
    'whole_drive':[('Find presentations in Work.', ['talk.pptx'], ['outside.pptx']),
                   ('Now find PDFs on the entire drive.', ['outside.pdf','report.pdf'], [])],
    'numbered':[('Find PPTX files in Work.', ['talk.pptx'], ['older.ppt','open.odp']),
                ('Explain the first one and what I would lose by deleting it.', ['talk.pptx'], [])],
    'programdata':[('What does program data contain?', [], []),
                   ('What would removing it affect?', [], [])],
    'duplicates':[('Explain Runner.', ['1.','2.','E:\\Runner','E:\\Other\\Runner'], []),
                   ('2', ['Other'], [])],
    'duplicate_files':[('Are there possible duplicate files in Copies?', ['a.zip','b.zip'], [])],
    'mixed':[('Find presentations in Work and explain what deleting them would lose.', ['talk.pptx','older.ppt'], [])],
    'general':[('Hello!', [], []),('What is the difference between a file and a folder?', [], [])],
    'word_family':[('Find Word documents and PDFs in Work.', ['letter.docx','report.pdf'], ['talk.pptx'])],
    'paraphrases':[('Could you locate every kind of document under Work, not just Word files?', ['talk.pptx','report.pdf','letter.docx','budget.xlsx','notes.txt','book.epub'], ['photo.jpg'])],
    'lost_slides':[("I have lost a slide deck. Could you look for presentations in Work?", ['talk.pptx','older.ppt','open.odp'], ['report.pdf'])],
    'media_words':[("I want both photographs and movie clips from Work.", ['photo.jpg','art.png','clip.mp4','film.mkv'], ['report.pdf'])],
    'content':[('Find documents containing the phrase quarterly revenue in Work.', [], [])],
}

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cases',nargs='*',default=list(CASES))
    parser.add_argument('--output',required=True)
    args=parser.parse_args();output=Path(args.output);output.mkdir(parents=True,exist_ok=True)
    records=[]
    print("Warming existing local model",flush=True)
    OllamaClient().warm()
    print("Model warm-up complete",flush=True)
    with tempfile.TemporaryDirectory() as tmp:
        result=scan(DATA)
        for r in result.records.values(): r.modified=int(time.time())-86400
        index=DriveIndex(str(Path(tmp)/'index.sqlite3'));index.update_scan(result,index_content=False)
        for case in args.cases:
            a=DriveAssistant(result,index=index);a.tools.index=index;a.index_status='ready'
            with patch.object(a.evidence,'_installed_applications',return_value=[]):
                for question,expected,excluded in CASES[case]:
                    reply=a.ask(question)
                    failures=[f'missing {s}' for s in expected if s.casefold() not in reply.casefold()]
                    failures += [f'unexpected {s}' for s in excluded if s.casefold() in reply.casefold()]
                    if a.last_timings.get('status') in {'fallback','loading_fallback'}: failures.append('fallback')
                    if case in {'meeting','documents','images','videos','audio','archives','combined','custom','extensionless','union','fullpath','size','paging','new_search','whole_drive','word_family','paraphrases','lost_slides','media_words'} and a.last_timings.get('status')!='verified_fact': failures.append('search did not use verified result path')
                    if case=='programdata' and (a.focus!=[r'E:\ProgramData'] or a.last_timings.get('status')!='model_answer'): failures.append('explanation follow-up lost its subject')
                    if case=='paging' and (not a.last_search or a.last_search['args'].get('limit')!=3): failures.append('requested page size not retained')
                    row={'case':case,'question':question,'reply':reply,'failures':failures,
                         'timings':dict(a.last_timings),'scope':a.scope,'focus':list(a.focus),
                         'search':a.last_search,'interpretation_plan':a._interpretation_plan,'lookups':a.last_context.get('lookups',[])}
                    records.append(row)
                    (output/'results.json').write_text(json.dumps(records,indent=2,ensure_ascii=False),encoding='utf-8')
                    print(json.dumps({'case':case,'question':question,'failures':failures,'seconds':a.last_timings.get('total_seconds'),'status':a.last_timings.get('status'),'model_calls':a.last_timings.get('model_calls')},ensure_ascii=False),flush=True)
    failed=sum(bool(r["failures"]) for r in records)
    print(f"Completed {len(records)} questions; {failed} need review.",flush=True)
    return int(bool(failed))

if __name__=='__main__':raise SystemExit(main())
