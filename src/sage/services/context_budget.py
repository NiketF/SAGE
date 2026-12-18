"""Token-aware context selection for the installed Qwen text-chat profile.

Vocabulary IDs are verified against local Ollama metadata. Raw text encoding
disables special-token shortcuts; explicit wrapper/schema/output reserves make
the bound conservative. Unavailable verification keeps the old 8K profile.
"""
from __future__ import annotations
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import urllib.request

ASSET_URL='https://huggingface.co/Qwen/Qwen3.5-4B/resolve/851bf6e806efd8d0a36b00ddf55e13ccb7b8cd0a/tokenizer.json'


class ContextBudget:
    def __init__(self, endpoint, model):
        self.endpoint=endpoint.rsplit('/',1)[0];self.model=model
        self.tokenizer=None;self.reason='Not prepared';self.system='';self.lock=threading.Lock()
        self._cache_worker = None

    @staticmethod
    def _cache_asset(asset):
        try:
            with urllib.request.urlopen(ASSET_URL, timeout=25) as response:
                raw = response.read(32 * 1024 * 1024 + 1)
            if len(raw) > 32 * 1024 * 1024:
                return
            json.loads(raw)
            asset.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=asset.parent, delete=False) as pending:
                path = Path(pending.name)
                try:
                    pending.write(raw)
                    pending.close()
                    path.replace(asset)
                finally:
                    path.unlink(missing_ok=True)
        except (OSError, ValueError):
            return

    def prepare(self, *, download_missing=True):
        with self.lock:
            if self.tokenizer is not None:return True
            if self._cache_worker is not None:return False
            try:
                if self.model!='qwen3.5:4b':raise ValueError('No verified tokenizer profile for this model')
                try:from tokenizers import Tokenizer
                except ImportError:
                    local=Path(__file__).resolve().parents[3]/'.deps'
                    if not (local/'tokenizers/__init__.py').is_file():raise
                    sys.path.insert(0,str(local));from tokenizers import Tokenizer
                asset = (Path(os.environ.get('LOCALAPPDATA') or Path.home())
                         / 'SAGE' / 'tokenizers' / 'qwen35-4b-851bf6e.json')
                if not asset.is_file():
                    if not download_missing:
                        self.reason = 'Tokenizer cache missing'
                        return False
                    # Keep the 8K fallback this session, avoiding a mid-session runner reload.
                    self._cache_worker = threading.Thread(target=self._cache_asset, args=(asset,),
                                                          daemon=True, name='sage-tokenizer-cache')
                    self._cache_worker.start()
                    self.reason = 'Tokenizer cache missing; preparing it for a future launch'
                    return False
                opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
                request=urllib.request.Request(self.endpoint+'/show',data=json.dumps({'model':self.model,'verbose':True}).encode(),headers={'Content-Type':'application/json'})
                with opener.open(request,timeout=10) as response:metadata=json.load(response)
                info=metadata.get('model_info',{})
                if info.get('tokenizer.ggml.pre')!='qwen35' or metadata.get('template','').strip()!='{{ .Prompt }}':
                    raise ValueError('Chat tokenizer/template profile is not verified')
                vocab=info.get('tokenizer.ggml.tokens',[])
                data=json.loads(asset.read_text(encoding='utf-8'))
                model=data.get('model',{})
                if model.get('type')!='BPE':raise ValueError('Unexpected tokenizer model')
                if not vocab or any(type(n) is not int or n>=len(vocab) or vocab[n]!=word for word,n in model.get('vocab',{}).items()):
                    raise ValueError('Tokenizer vocabulary does not match installed model')
                merges=info.get('tokenizer.ggml.merges',[])
                asset_merges=[' '.join(pair) if isinstance(pair,list) else pair for pair in model.get('merges',[])]
                if asset_merges!=merges:raise ValueError('Tokenizer merges do not match installed model')
                # Special strings are counted as ordinary text, which cannot
                # undercount native recognition of a one-token special marker.
                data['added_tokens']=[];data['post_processor']=None
                data['truncation']=None;data['padding']=None
                self.tokenizer=Tokenizer.from_str(json.dumps(data,ensure_ascii=False))
                self.tokenizer.no_truncation();self.tokenizer.no_padding()
                self.system=metadata.get('system','');self.reason='Verified local vocabulary, merges and text-chat profile'
                self.fingerprint=hashlib.sha256(asset.read_bytes()).hexdigest()
                return True
            except Exception as exc:
                self.reason=str(exc);self.tokenizer=None;return False

    def select(self,messages,tools,response_format,max_tokens,preferred):
        if self.tokenizer is None:
            return 8192,{'context_guard':'baseline_8192_tokenizer_unavailable','context_guard_reason':self.reason}
        if any(not isinstance(row.get('content',''),str) for row in messages):
            raise RuntimeError('The local text profile cannot safely size this input type.')
        count=lambda text:len(self.tokenizer.encode(text,add_special_tokens=False).ids)
        # Native Qwen text chat uses short role/turn markers. 128 tokens per
        # message + 128 fixed tokens exceed its wrapper overhead. Tool schemas
        # and output headroom are included, even when schema stays in grammar.
        bound=sum(count(row.get('content',''))+count(json.dumps({key:value for key,value in row.items() if key!='content'},ensure_ascii=False)) for row in messages)+count(self.system)+128*(len(messages)+1)
        if response_format:bound+=count(json.dumps(response_format,ensure_ascii=False,separators=(',',':')))
        if tools:bound+=count(json.dumps(tools,ensure_ascii=False))+1024
        needed=bound+max_tokens
        window=preferred if needed<=preferred else 8192
        if needed>window:
            raise RuntimeError('This question needs more context than the local profile can safely process. Your conversation is retained. Ask about a smaller scope.')
        return window,{'context_guard':'verified_tokenizer_upper_bound','context_input_bound':bound,'context_output_reserve':max_tokens,'context_profile_tokens':window}
