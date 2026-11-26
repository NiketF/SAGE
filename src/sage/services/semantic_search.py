"""Local, persistent hybrid retrieval over metadata and already-approved text."""
from __future__ import annotations

import hashlib
import http.client
import json
import math
import mimetypes
import ntpath
import os
from pathlib import Path
import socket
import sqlite3
import struct
import sys
import threading
import time
import urllib.parse
from contextlib import contextmanager

from .local_ai import OLLAMA_CHAT_URL
from .local_database import FILE_CATEGORIES, category_extensions

MODEL='all-minilm:22m'
DIMENSIONS=384
PROFILE='metadata-approved-text-v2'


def vector_extension():
    try:
        import sqlite_vec
    except ImportError:
        # Source checkouts may carry isolated dependencies; installed builds use
        # the declared package dependency. Never load an arbitrary DLL path.
        local=Path(__file__).resolve().parents[3]/'.deps'
        if not (local/'sqlite_vec/__init__.py').is_file():
            raise RuntimeError('The sqlite-vec package is required for semantic search.')
        sys.path.insert(0,str(local))
        import sqlite_vec
    return sqlite_vec


class LocalEmbeddings:
    def __init__(self):
        endpoint=urllib.parse.urlsplit(OLLAMA_CHAT_URL)
        if endpoint.scheme!='http' or endpoint.hostname not in {'localhost','127.0.0.1','::1'}:
            raise ValueError('Embedding requests must stay on the local Ollama service.')
        self.host=endpoint.hostname;self.port=endpoint.port or 11434
        self._query_connection=None
        self._lock=threading.Lock()
        self._cached_model=None
        self._checked=0.0
        # An eight-logical-core host improved background throughput with four
        # threads. Keep modest hosts and interactive requests at two.
        self._background_threads=4 if (os.cpu_count() or 1)>=8 else 2

    def available(self,refresh=False):
        if not refresh and time.monotonic()-self._checked<15:return self._cached_model
        conn=http.client.HTTPConnection(self.host,self.port,timeout=2)
        try:
            conn.request('GET','/api/tags');response=conn.getresponse()
            data=json.loads(response.read(1024*1024))
            self._cached_model=next((row for row in data.get('models',[]) if row.get('name')==MODEL),None)
            self._checked=time.monotonic()
            return self._cached_model
        except (OSError,ValueError,http.client.HTTPException):return None
        finally:conn.close()

    def download(self,progress,cancelled):
        conn=http.client.HTTPConnection(self.host,self.port,timeout=90)
        try:
            conn.request('POST','/api/pull',json.dumps({'model':MODEL,'stream':True}),{'Content-Type':'application/json'})
            response=conn.getresponse()
            if response.status!=200:raise RuntimeError('Ollama could not download the embedding model.')
            while not cancelled():
                line=response.readline(65536)
                if not line:break
                data=json.loads(line)
                if data.get('error'):raise RuntimeError(data['error'])
                total=data.get('total',0);done=data.get('completed',0)
                progress(f"Downloading local search model: {done/total:.0%}" if total else data.get('status','Preparing semantic search…'))
                if data.get('status')=='success':break
        finally:conn.close()
        if cancelled():raise InterruptedError('Semantic setup cancelled.')
        if not self.available(refresh=True):raise RuntimeError('The embedding model download did not complete.')

    def cancel_query(self):
        with self._lock:conn=self._query_connection
        if conn and conn.sock:
            try:conn.sock.shutdown(socket.SHUT_RDWR)
            except OSError:pass
            conn.close()

    def embed(self,texts,*,query=False):
        conn=http.client.HTTPConnection(self.host,self.port,timeout=5 if query else 30)
        if query:
            with self._lock:self._query_connection=conn
        try:
            payload={'model':MODEL,'input':texts,'dimensions':DIMENSIONS,'truncate':True,'keep_alive':'15m',
                     'options':{'num_gpu':0,'num_thread':2 if query else self._background_threads,'num_batch':64}}
            conn.request('POST','/api/embed',json.dumps(payload),{'Content-Type':'application/json'})
            response=conn.getresponse();data=json.loads(response.read(8*1024*1024))
            if response.status!=200 or data.get('error'):raise RuntimeError(data.get('error','Local embedding failed.'))
            vectors=data.get('embeddings',[])
            if len(vectors)!=len(texts):raise RuntimeError('The embedding model returned an incomplete batch.')
            normalized=[]
            for row in vectors:
                if len(row)!=DIMENSIONS or not all(type(v) in (int,float) and math.isfinite(v) for v in row):
                    raise RuntimeError('The embedding model returned an invalid vector.')
                length=math.sqrt(sum(v*v for v in row))
                if not length:raise RuntimeError('The embedding model returned an empty vector.')
                normalized.append(struct.pack('<'+'f'*DIMENSIONS,*(v/length for v in row)))
            return normalized
        except (OSError,ValueError,http.client.HTTPException) as exc:
            raise RuntimeError(f'Local embedding service is unavailable: {exc}') from exc
        finally:
            if query:
                with self._lock:
                    if self._query_connection is conn:self._query_connection=None
            conn.close()


class SemanticIndex:
    def __init__(self,index):
        self.index=index;self.client=LocalEmbeddings()
        self.foreground=threading.Event();self.paused=threading.Event()
        self._query_cancel=threading.Event()
        self._schema=False;self._profile=None
        self._query_vectors={}
        self.state={'state':'not_started','indexed':0,'total':0,'message':'Scan a drive to search by meaning.'}

    @contextmanager
    def connect(self):
        extension=vector_extension()
        with self.index._connect() as conn:
            conn.enable_load_extension(True)
            try:extension.load(conn)
            finally:conn.enable_load_extension(False)
            yield conn

    def ensure(self):
        if self._schema:return
        self.index.ensure_schema()
        with self.connect() as conn:
            conn.execute('CREATE TABLE IF NOT EXISTS semantic_state(key TEXT PRIMARY KEY,value TEXT NOT NULL)')
            conn.execute('CREATE TABLE IF NOT EXISTS semantic_docs(id INTEGER PRIMARY KEY,path TEXT UNIQUE NOT NULL,drive TEXT NOT NULL,source_stamp INTEGER NOT NULL,fingerprint TEXT NOT NULL,description TEXT NOT NULL)')
            conn.execute('CREATE INDEX IF NOT EXISTS idx_semantic_drive ON semantic_docs(drive,source_stamp)')
            existing=conn.execute("SELECT sql FROM sqlite_master WHERE name='semantic_vectors'").fetchone()
            if existing and f'float[{DIMENSIONS}]' not in existing[0]:
                conn.execute('DROP TABLE semantic_vectors');conn.execute('DELETE FROM semantic_docs')
            conn.execute(f'CREATE VIRTUAL TABLE IF NOT EXISTS semantic_vectors USING vec0(embedding float[{DIMENSIONS}] distance_metric=cosine)')
        self._schema=True

    def activate_profile(self):
        model=self.client.available()
        if not model:raise RuntimeError('The local semantic model is not ready yet. Automatic background preparation may still be running.')
        profile=f"{MODEL}|{model['digest']}|{DIMENSIONS}|{PROFILE}"
        self.ensure()
        with self.connect() as conn:
            old=conn.execute("SELECT value FROM semantic_state WHERE key='profile'").fetchone()
            if not old or old[0]!=profile:
                conn.execute('DELETE FROM semantic_vectors');conn.execute('DELETE FROM semantic_docs')
                conn.execute("INSERT OR REPLACE INTO semantic_state VALUES('profile',?)",(profile,))
                self._query_vectors.clear()
        self._profile=profile

    def cancel_query(self):
        self._query_cancel.set();self.client.cancel_query()

    def rank_preview(self, query, candidates, *, order=None):
        # Rank an already verified shortlist using the same local model. This
        # neither reads file contents nor waits for the persistent vector table.
        if not candidates:
            return []
        if self._query_cancel.is_set():
            raise InterruptedError('Similarity search cancelled.')
        descriptions=[f"Name: {ntpath.basename(row['path'])}\nPath: {row['path']}\nKind: {row['kind']}"[:1200]
                      for row in candidates]
        vectors=self.client.embed([query[:1200],*descriptions],query=True)
        if self._query_cancel.is_set():
            raise InterruptedError('Similarity search cancelled.')
        unpack=struct.Struct('<'+'f'*DIMENSIONS).unpack
        target=unpack(vectors[0])
        ranked=[]
        for row,vector in zip(candidates,vectors[1:]):
            score=sum(left*right for left,right in zip(target,unpack(vector)))
            ranked.append({**row,'similarity':round(score,3),'match_sources':['vector','metadata shortlist'],
                           'semantic_basis':'verified name and path'})
        ranked.sort(key=lambda row:-row['similarity'])
        return self._order_candidates(ranked,order)

    def build(self,result,*,cancelled,progress):
        self.activate_profile()
        profile=self._profile
        drive=result.volume.drive.upper();root=drive+'\\'
        with self.index._connect() as conn:
            revision=conn.execute('SELECT indexed_at FROM files WHERE path=?',(root,)).fetchone()
            if revision is None:
                raise RuntimeError('The completed file index has no drive revision.')
            stamp=revision[0]
            total=conn.execute('SELECT COUNT(*) FROM files WHERE scan_drive=? AND path<>?',(drive,root)).fetchone()[0]
        done=0
        self.build_metrics={'prepare_seconds':0.0,'embed_seconds':0.0,'write_seconds':0.0,
                            'embedded':0,'reused':0}
        self.state={'state':'building','indexed':0,'total':total,'message':'Preparing semantic vectors…'}
        # File-format metadata, not phrase-to-intent or folder-specific answers.
        formats={}
        for key in FILE_CATEGORIES:
            for suffix in dict.fromkeys(category_extensions(key)):
                formats.setdefault(suffix, []).append(key.replace('_', ' '))
        def describe(record,path,snippets_by_path):
            extension=ntpath.splitext(record.name)[1].casefold()
            families=formats.get(extension, ())
            parts=[f"Name: {record.name}",f"Path and hierarchy: {path[:2000]}",
                   'Kind: '+('folder' if record.is_directory else 'file'),
                   f"Format inferred from suffix: {extension or 'none'}; {', '.join(families)}; {mimetypes.guess_type(path)[0] or 'unknown'}"]
            link=bool(record.attributes & (0x400|0x1000|0x400000))
            if record.is_directory and not link:
                children=result.children.get(record.frn,())
                names=[result.records[n].name for n in children[:12] if n in result.records]
                parts.append(f"Observed direct children (sample of {len(children)}): "+'; '.join(names)[:1000])
            if not record.is_directory and self.index._safe_for_content_index(path,extension,link):
                snippets=snippets_by_path.get(path,())
                if snippets:parts.insert(1,'Existing approved text excerpts: '+'\n'.join(snippets)[:1200])
            return '\n'.join(parts)[:2200]
        batch=[]
        last_progress=0.0

        def verify_revision(conn):
            conn.execute('BEGIN IMMEDIATE')
            active=conn.execute('SELECT indexed_at FROM files WHERE path=?',(root,)).fetchone()
            cached=conn.execute("SELECT value FROM semantic_state WHERE key='profile'").fetchone()
            if cancelled() or active is None or active[0]!=stamp or cached is None or cached[0]!=profile:
                raise InterruptedError('Semantic indexing superseded by a newer scan or model.')

        def commit(records):
            nonlocal done,last_progress
            while self.foreground.is_set() or self.paused.is_set():
                if cancelled():raise InterruptedError('Semantic indexing cancelled.')
                time.sleep(.1)
            if cancelled():raise InterruptedError('Semantic indexing cancelled.')
            changed=[];reuse=[]
            started=time.perf_counter()
            paths=[path for _,path in records]
            placeholders=','.join('?' for _ in paths)
            snippets={}
            with self.index._connect() as conn:
                previous={row['path']:row for row in conn.execute(
                    'SELECT path,id,fingerprint FROM semantic_docs WHERE path IN ('+placeholders+')',paths)}
                for row in conn.execute('SELECT path,snippet FROM content_chunks WHERE path IN ('
                        +placeholders+') ORDER BY path,chunk_index',paths):
                    parts=snippets.setdefault(row['path'],[])
                    if len(parts)<3:
                        parts.append(row['snippet'])
            for record,path in records:
                description=describe(record,path,snippets)
                identity=previous.get(path)
                fingerprint=hashlib.sha256((profile+'\0'+description+'\0'+str((record.modified,record.logical_size,record.attributes))).encode()).hexdigest()
                if identity and identity['fingerprint']==fingerprint:
                    reuse.append(identity['id'])
                else:
                    changed.append((path,description,fingerprint,identity['id'] if identity else None))
            self.build_metrics['prepare_seconds']+=time.perf_counter()-started
            started=time.perf_counter()
            vectors=self.client.embed([text for _,text,_,_ in changed]) if changed else []
            self.build_metrics['embed_seconds']+=time.perf_counter()-started
            if cancelled() or self._profile!=profile:
                raise InterruptedError('Semantic indexing cancelled or model changed.')
            started=time.perf_counter()
            with self.connect() as conn:
                verify_revision(conn)
                conn.executemany('UPDATE semantic_docs SET source_stamp=? WHERE id=?',[(stamp,n) for n in reuse])
                for (path,text,fingerprint,identity),vector in zip(changed,vectors):
                    if identity is not None:
                        conn.execute('DELETE FROM semantic_vectors WHERE rowid=?',(identity,))
                        conn.execute('UPDATE semantic_docs SET drive=?,source_stamp=?,fingerprint=?,description=? WHERE id=?',(drive,stamp,fingerprint,text,identity))
                    else:
                        identity=conn.execute('INSERT INTO semantic_docs(path,drive,source_stamp,fingerprint,description) VALUES(?,?,?,?,?)',(path,drive,stamp,fingerprint,text)).lastrowid
                    conn.execute('INSERT INTO semantic_vectors(rowid,embedding) VALUES(?,?)',(identity,vector))
            self.build_metrics['write_seconds']+=time.perf_counter()-started
            self.build_metrics['embedded']+=len(changed)
            self.build_metrics['reused']+=len(reuse)
            done+=len(records)
            self.state={'state':'paused' if self.paused.is_set() else 'building','indexed':done,'total':total,'message':f'Semantic index: {done:,}/{total:,} items · metadata + approved text'}
            now=time.monotonic()
            if now-last_progress>=.25:
                progress(dict(self.state))
                last_progress=now
        for record,path,parent in result.iter_paths():
            if cancelled():raise InterruptedError('Semantic indexing cancelled.')
            if parent is None:continue
            batch.append((record,path))
            # Amortize embedding requests and write transactions. Yield to
            # foreground chat before starting each bounded batch.
            if len(batch)==32:commit(batch);batch=[]
        if batch:commit(batch)
        with self.connect() as conn:
            verify_revision(conn)
            stale=conn.execute('SELECT id FROM semantic_docs WHERE drive=? AND source_stamp<>?',(drive,stamp)).fetchall()
            conn.executemany('DELETE FROM semantic_vectors WHERE rowid=?',[(row[0],) for row in stale])
            conn.execute('DELETE FROM semantic_docs WHERE drive=? AND source_stamp<>?',(drive,stamp))
        self.state={'state':'ready','indexed':done,'total':total,'message':f'Semantic search ready: {done:,} items · metadata + approved text'}
        progress(dict(self.state))

    def keyword_preview(self, query, *, scope, limit=8, offset=0, reason, **filters):
        if self._query_cancel.is_set():
            raise InterruptedError('Similarity search cancelled.')
        if ntpath.isabs(query):
            return {'error': reason + ' Try a topic or an exact file search in the meantime.'}
        order = filters.pop('sort', None)
        where, args = self.index.metadata_conditions(scope=scope, sort=order or 'largest', **filters)
        predicate = ' AND '.join(where)
        terms = ' OR '.join('"' + word.replace('"', '""') + '"' for word in query.split()[:12])
        candidates = {}
        if terms:
            started = time.monotonic()
            try:
                with self.index._connect() as conn:
                    conn.set_progress_handler(
                        lambda: int(self._query_cancel.is_set() or time.monotonic()-started > 1.5), 10000)
                    for name in dict.fromkeys([query, *query.split()[:8]]):
                        rows = conn.execute(
                            'SELECT path,name,is_directory,logical_bytes,allocated_bytes,modified_time FROM files '
                            'WHERE casefold(name)=? AND ' + predicate + ' LIMIT 16', [name.casefold(), *args])
                        for row in rows:
                            candidates[row['path']] = dict(row)
                    scope_key = ntpath.normpath(scope).casefold().rstrip("\\")
                    scope_prefix = scope_key + "\\"
                    folder_terms = tuple(dict.fromkeys(word.casefold() for word in query.split()[:8]))
                    for term in folder_terms:
                        folders = conn.execute(
                            'SELECT path FROM files WHERE casefold(name)=? AND is_directory=1 '
                            'AND casefold(path)>=? AND casefold(path)<? LIMIT 8',
                            (term, scope_prefix, scope_key + ']'),
                        ).fetchall()
                        for (folder,) in folders:
                            prefix = folder.casefold().rstrip("\\") + "\\"
                            for row in conn.execute(
                                'SELECT path,name,is_directory,logical_bytes,allocated_bytes,modified_time FROM files '
                                'WHERE casefold(path)>=? AND casefold(path)<? AND ' + predicate + ' LIMIT 16',
                                [prefix, prefix[:-1] + ']', *args],
                            ):
                                candidates.setdefault(row['path'], dict(row))
                            if len(candidates) >= 64:
                                break
                        if len(candidates) >= 64:
                            break
                    conn.create_function('approved_preview_path', 1, lambda path:
                        self.index._safe_for_content_index(path, ntpath.splitext(path)[1].casefold(), False),
                        deterministic=True)
                    rows = conn.execute(
                        'SELECT f.path,f.name,f.is_directory,f.logical_bytes,f.allocated_bytes,f.modified_time '
                        'FROM content_fts JOIN content_chunks c ON c.rowid=content_fts.rowid '
                        'JOIN (SELECT * FROM files WHERE ' + predicate + ') f ON f.path=c.path '
                        'WHERE content_fts.snippet MATCH ? AND approved_preview_path(f.path) LIMIT 64', [*args, terms])
                    for row in rows:
                        candidates.setdefault(row['path'], {**dict(row), 'text_keyword':True})
            except sqlite3.OperationalError as exc:
                if getattr(exc, 'sqlite_errorcode', None) != sqlite3.SQLITE_INTERRUPT:
                    raise
        if self._query_cancel.is_set():
            raise InterruptedError('Similarity search cancelled.')
        rows = self._order_candidates(list(candidates.values())[:64], order)
        for row in rows:
            row.update(match_sources=['keyword'], semantic_basis='keyword preview')
        end = offset+limit
        return {'items':rows[offset:end], 'candidates':rows, 'offset':offset,
                'next_offset':end if end < len(rows) else None, 'keyword_only':True,
                'coverage':reason + ' This preview matches names, folder paths, and approved text keywords.'}

    @staticmethod
    def _order_candidates(candidates, order):
        if order == 'name':
            candidates.sort(key=lambda row: (row['name'].casefold(), row['path']))
        elif order:
            column = 'modified_time' if order in {'recent', 'oldest'} else 'allocated_bytes'
            direction = 1 if order in {'smallest', 'oldest'} else -1
            candidates.sort(key=lambda row: (row.get(column) is None, (row.get(column) or 0)*direction, row['path']))
        return candidates

    def search(self,query,*,scope,limit=8,offset=0,**filters):
        self._query_cancel.clear()
        if len(query)>2000:raise ValueError('Keep semantic queries within 2,000 characters.')
        if self.state.get('state') != 'ready' and not self.state.get('indexed'):
            reason = ('Similarity matches are temporarily unavailable.'
                      if self.state.get('state') == 'unavailable'
                      else 'The first similarity matches are still being prepared.')
            return self.keyword_preview(query, scope=scope, limit=limit, offset=offset, reason=reason, **filters)
        self.activate_profile()
        reference=ntpath.isabs(query)
        if reference:
            with self.connect() as conn:
                row=conn.execute('SELECT v.embedding FROM semantic_vectors v JOIN semantic_docs d ON d.id=v.rowid JOIN files f ON f.path=d.path AND f.indexed_at=d.source_stamp WHERE d.path=?',(query,)).fetchone()
            if not row:raise RuntimeError('The reference item has no current semantic vector yet. Let indexing finish first.')
            vector=row[0]
            filters['excluded_paths']=(*filters.get('excluded_paths',()),query)
        else:
            key=(self._profile,query)
            if key not in self._query_vectors:
                vector=self.client.embed([query],query=True)[0]
                if len(self._query_vectors)>=32:self._query_vectors.clear()
                self._query_vectors[key]=vector
            vector=self._query_vectors[key]
        order=filters.pop('sort',None)
        filters.pop('query',None)
        where,args=self.index.metadata_conditions(scope=scope,sort=order or 'largest',**filters)
        valid='SELECT d.id FROM semantic_docs d JOIN (SELECT * FROM files WHERE '+' AND '.join(where)+') f ON f.path=d.path AND f.indexed_at=d.source_stamp'
        started=time.monotonic()
        with self.connect() as conn:
            conn.set_progress_handler(lambda:int(self._query_cancel.is_set() or time.monotonic()-started>8),10000)
            try:
                nearest=conn.execute('SELECT rowid,distance FROM semantic_vectors WHERE embedding MATCH ? AND k=? AND rowid IN ('+valid+')',[vector,64,*args]).fetchall()
            except sqlite3.OperationalError as exc:
                if getattr(exc, 'sqlite_errorcode', None) == sqlite3.SQLITE_INTERRUPT:
                    raise
                # Some SQLite/vector builds reject this filter in native KNN.
                nearest=conn.execute('SELECT v.rowid,vec_distance_cosine(v.embedding,?) distance FROM semantic_vectors v WHERE v.rowid IN ('+valid+') ORDER BY distance LIMIT 64',[vector,*args]).fetchall()
            scored={};similarities={};sources={}
            for rank,row in enumerate(nearest,1):
                scored[row[0]]=1/(60+rank);similarities[row[0]]=round(1-float(row[1]),4);sources[row[0]]=['vector']
            lexical_query=ntpath.basename(query) if reference else query
            # The keyword contribution has its own bounded query budget. A
            # broad keyword lookup must not discard verified vector results.
            lexical = self.keyword_preview(lexical_query, scope=scope, limit=40,
                reason='', **filters)['candidates']
            conn.set_progress_handler(lambda: int(self._query_cancel.is_set()), 10000)
            seen=set()
            for rank,row in enumerate(lexical,1):
                if row['path'] in seen:continue
                seen.add(row['path'])
                found=conn.execute(
                    'SELECT d.id FROM semantic_docs d JOIN files f ON f.path=d.path AND f.indexed_at=d.source_stamp '
                    'WHERE d.path=?', (row['path'],)).fetchone()
                if not found:continue
                identity=found[0];scored[identity]=scored.get(identity,0)+1/(60+rank)
                sources.setdefault(identity,[]).append('keyword')
            ranked=sorted(scored,key=lambda n:(-scored[n],n))[:64]
            candidates=[]
            for identity in ranked:
                row=conn.execute('SELECT f.path,f.name,f.is_directory,f.logical_bytes,f.allocated_bytes,f.modified_time,d.description FROM semantic_docs d JOIN files f ON f.path=d.path AND f.indexed_at=d.source_stamp WHERE d.id=?',(identity,)).fetchone()
                if row:
                    data=dict(row);description=data.pop('description')
                    snippet=description.partition('Existing approved text excerpts: ')[2].split('\nPath and hierarchy:',1)[0][:600]
                    candidates.append({**data,'similarity':similarities.get(identity),'match_sources':sources[identity],
                        'snippet':snippet,'semantic_basis':'metadata + existing approved text' if snippet else 'metadata only'})
            self._order_candidates(candidates, order)
            conn.set_progress_handler(None,0)
        end=offset+limit
        state = dict(self.state)
        coverage = ('Indexing is still running. This search used the available vectors. '
                    if state.get('state') != 'ready' else '')
        return {'items':candidates[offset:end],'candidates':candidates,'offset':offset,
                'next_offset':end if end<len(candidates) else None,
                'coverage':coverage+'Matches use filenames, hierarchy and existing approved text.',
                'order':order or 'hybrid relevance'}
