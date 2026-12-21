"""Validated read-only conversational tools for drive Q&A."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import heapq
import ntpath
import os
import sqlite3
import time
import re
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR, localcontext
from datetime import datetime, timezone
from ..platform.windows.delete_access import personal_folders, personal_storage_path, registered_service_images, windows_system_path
from .known_folders import describe
from .driver_protection import contains_driver_files, driver_related, driver_suite_container
from .deletion_review import catalog_snapshot, recommendation_explanation, review_service_snapshot, shared_component
from .cleanup import find_cleanup_suggestions, CleanupSuggestion
from .evidence import format_bytes

from .local_database import DriveIndex, mime_extensions, FILE_CATEGORIES, category_extensions
from .retrieval import ScanEvidence, assess_path

FACT_FIELDS=['size','logical_size','modified','files','folders','items','direct_files','direct_folders','direct_items','drive_capacity']


def application_review_lines(apps):
    """Describe verified app registrations from a read-only review."""
    lines = []
    optional = [app for app in apps if app.get('action', 'review_for_uninstall') == 'review_for_uninstall'
                and not app.get('services')]
    if optional:
        lines.append('**Apps to review for uninstall**')
        for app in optional:
            publisher = f" by {app['publisher']}" if app.get('publisher') else ""
            size = f" Scan size: {app['space']}." if app.get('space') and app['space'] != 'pending' else ""
            description = ' '.join((app.get('description') or '').split())[:240]
            purpose = f" {description}" if description else ''
            lines.append(f"**{app['name']}** · `{app['path']}`{size} "
                         f"Windows registers it as an installed app{publisher}.{purpose} "
                         "Uninstalling it removes the app. Work that uses it may stop.")
        lines.append('Use Windows Installed apps for these applications.')
    for app in apps:
        if app.get('action') == 'inside_installation':
            lines.append(f"This folder is inside the registered installation of **{app['name']}** "
                         f"at `{app['path']}`. Deleting individual files can stop the app from working.")
        if app.get('protection_reason'):
            lines.append(f"**Keep {app['name']} in place.** `{app['path']}`. {app['protection_reason']}")
        if app.get('services'):
            lines.append(f"**Keep {app['name']} in place.** Windows loads a service or driver from "
                         f"`{app['path']}` ({', '.join(app['services'][:5])}). Removing it can stop that component.")
    if any(app.get('services_complete') is False for app in optional):
        lines.append('Some service records could not be read. Check dependencies before uninstalling.')
    return lines


REMOVAL_PAGE_SIZE = 10


def removal_options(apps, cleanup, reviewed=(), *, protected_paths=(), reviewed_items=(), include_review=False):
    """Rank eligible entries together by scan allocation."""
    rows = [dict(app) for app in apps if app.get('action', 'review_for_uninstall') == 'review_for_uninstall']
    rows.extend({'path': item.path, 'name': item.title, 'space': format_bytes(item.allocated),
                 'allocated': item.allocated, 'cleanup_reason': item.reason} for item in cleanup)
    unique = {ntpath.normcase(ntpath.normpath(row['path'])): row for row in rows}
    blocked = {ntpath.normcase(ntpath.normpath(item['path'])) for item in reviewed_items
               if item['verdict'] == 'Keep' or item.get('personal_data')}
    for item in reviewed:
        key = ntpath.normcase(ntpath.normpath(item['path']))
        row = unique.setdefault(key, {'path': item['path'], 'name': ntpath.basename(item['path'])})
        purpose, impact = recommendation_explanation(item)
        row.update(space=item['size'], allocated=item['allocated'], review_purpose=purpose,
                   review_impact=impact, review_route=item['removal_route'], direct_cleanup=item.get('direct_cleanup', False),
                   contents_only=item.get('contents_only', False), app_review=item.get('app_review', False))
        if item['verdict'] == 'Needs review':
            row['review_verdict'] = item['verdict']
            row['software_services'] = item.get('software_services', ())
        if owner := item.get('installed_owner'):
            row['name'] = owner['name']
        if item.get('app_review'):
            row['action'] = 'review_for_uninstall'
            if item.get('contents_examples') and not any(text for _, text in item.get('application_details', ())):
                files = ', '.join(f'`{name}`' for name in item['contents_examples'])
                row['review_purpose'] = f'Contains program files such as {files}.'
    for item in reviewed_items:
        if item.get('software_services') and item['verdict'] == 'Removable with conditions' and item['removal_route']:
            key = ntpath.normcase(ntpath.normpath(item['path']))
            row = unique.setdefault(key, {'path': item['path'], 'name': ntpath.basename(item['path'])})
            purpose, impact = recommendation_explanation(item)
            row.update(space=item['size'], allocated=item['allocated'], review_purpose=purpose,
                       review_impact=impact, review_route=item['removal_route'])
        row = unique.get(ntpath.normcase(ntpath.normpath(item['path'])))
        if row and row.get('action') == 'review_for_uninstall' and (
                any(description for _, description in item.get('application_details', ())) or item.get('program_evidence')):
            row['review_purpose'], row['review_impact'] = recommendation_explanation(item)
            row['review_route'] = item['removal_route']
    if include_review:
        for item in reviewed_items:
            key = ntpath.normcase(ntpath.normpath(item['path']))
            if key in unique or key in blocked:
                continue
            purpose, impact = recommendation_explanation(item)
            unique[key] = {'path': item['path'], 'name': ntpath.basename(item['path']),
                           'space': item['size'], 'allocated': item['allocated'],
                           'review_purpose': purpose, 'review_impact': impact,
                           'review_route': item['removal_route'], 'review_verdict': item['verdict']}
    eligible = (row for key, row in unique.items()
                if key not in blocked and not any(ScanEvidence.within(row['path'], path) or ScanEvidence.within(path, row['path'])
                           for path in protected_paths))
    return sorted(eligible, key=lambda row: (row.get('allocated') is None,
                                             -(row.get('allocated') or 0), row['path'].casefold()))


def assessed_options(report, *, include_review=False):
    """Use the same verified operations and personal review rows on every surface."""
    excluded = set(report.get('excluded_folders', ()))
    options = removal_options((), (), report.pop('ranked_cleanup', ()),
                              protected_paths=report.pop('ranked_protected_paths', ()),
                              reviewed_items=[item for item in report['items']
                                              if ntpath.normcase(item['path']) not in excluded],
                              include_review=include_review)
    rows = {ntpath.normcase(row['path']): row for row in options}
    if report.get('shortlist'):
        # Pick the specific supported action when two reported routes overlap.
        covered = set()
        for key in rows:
            parent = ntpath.dirname(key)
            while parent != key:
                if parent in rows:
                    covered.add(parent)
                key, parent = parent, ntpath.dirname(parent)
        rows = {key: row for key, row in rows.items() if key not in covered}
    for row in report.get('directory_reviews', ()):
        rows.setdefault(ntpath.normcase(row['path']), row)
    for row in report.get('personal_reviews', ()):
        rows[ntpath.normcase(row['path'])] = dict(row, review_verdict='Needs review')
    return sorted(rows.values(), key=lambda row: (row.get('allocated') is None,
                  -(row.get('allocated') or 0), row['path'].casefold()))


def application_removal_details(row):
    """Use registration text and recognizable software categories, not product exceptions."""
    purpose = ' '.join((row.get('description') or '').split())[:180].rstrip('.')
    identity = f"{row['name']} {purpose}"
    categories = (
        (r'\b(?:media player|video player|audio player)\b',
         'Plays media files and streams.', 'Files and streams opened with this player will need another player.'),
        (r'\b(?:web browser|internet browser)\b',
         'Opens websites and web apps.', 'Shortcuts that open this browser need another browser. Save any needed profile data first.'),
        (r'\b(?:text editor|code editor|document editor)\b',
         'Edits files and projects.', 'Shortcuts and tools that launch this editor may stop working.'),
        (r'\b(?:ai models?|local ai|model runner)\b',
         'Runs local AI models.', 'Tools and projects that send model requests to this application will need another provider.'),
    )
    for pattern, role, impact in categories:
        if re.search(pattern, identity, re.I):
            return f'{role} {impact}'
    if not purpose:
        files = ', '.join(f'`{name}`' for name in row.get('observed_files', ()))
        purpose = (f'Contains program files such as {files}' if files
                   else 'Windows identifies this as the application’s installation folder')
    return f"{purpose}. Files opened with {row['name']} and tools that launch it may need an alternative."


def removal_option_page(rows, offset=0, *, limit=REMOVAL_PAGE_SIZE, unified=False):
    page = rows[offset:] if limit is None else rows[offset:offset + limit]
    if not page:
        return []
    heading = 'Cleanup review' if unified else 'Removal options'
    lines = [f'**{heading} by disk space ({offset + 1}–{offset + len(page)} of {len(rows)})**']
    for index, row in enumerate(page, offset + 1):
        reason = row.get('review_impact') or row.get('cleanup_reason')
        if reason is None:
            reason = (application_removal_details(row) +
                      " You can uninstall it if you no longer use it. Use Installed apps and keep any app data you still need.")
        size = row.get('space')
        if not size or size == 'pending':
            size = 'size unavailable'
        purpose = row.get('review_purpose') or ''
        route = row.get('review_route') or ''
        details = ' '.join(part for part in (
            row.get('review_explanation') or ' '.join(part for part in (purpose, reason) if part),
            route or (row.get('method') if row.get('review_explanation') else ''),
        ) if part)
        if limit is None:
            verdict = row.get('review_verdict') or (
                'Review uninstall' if row.get('action') == 'review_for_uninstall' else 'Cleanup with conditions')
            lines.append(f"**`{row['path']}` ({size})** · {verdict}\n\n{details}")
        else:
            verdict = row.get('review_verdict')
            prefix = f'**{verdict}.** ' if verdict else ''
            lines.append(f"{index}. **{row['name']}** · `{row['path']}` ({size}). {prefix}{details}")
    return lines


def size_bound(value, *, lower):
    """Use the same 1024-based units as format_bytes, without model arithmetic."""
    match=re.fullmatch(r'\s*(>=|<=|>|<)?\s*(\d+(?:\.\d+)?)\s*(bytes?|[kmgtpe]i?b|b)\s*',value,re.I)
    if not match or len(value)>100:
        raise ValueError('Supply a literal size with units, such as 25 KB.')
    comparison,amount,unit=match.groups()
    if comparison and comparison not in ({'>','>='} if lower else {'<','<='}):
        raise ValueError('Size comparison conflicts with its bound.')
    unit=unit.casefold().replace('i','')
    power=0 if unit in {'byte','bytes','b'} else 'kmgtpe'.index(unit[0])+1
    with localcontext() as context:
        context.prec=max(28,len(amount)+20)
        amount=Decimal(amount)*(1024**power)
    strict=comparison in {'>','<'}
    rounding=ROUND_FLOOR if lower==strict else ROUND_CEILING
    result=int(amount.to_integral_value(rounding=rounding))+(1 if lower else -1)*int(strict)
    if not 0<=result<=2**63-1:
        raise ValueError('Size is outside the supported byte range.')
    return result


@dataclass(frozen=True)
class ToolSpec:
    required: tuple[str, ...]
    optional: tuple[str, ...] = ()


class ToolRegistry:
    """Executes only approved read-only tools with strict argument validation."""

    _SPECS: dict[str, ToolSpec] = {
        'query_drive': ToolSpec(('group_by', 'aggregate'), ('scope', 'limit')),
        "search_names": ToolSpec(("query",), ("scope", "limit")),
        "search_content": ToolSpec(("query",), ("scope", "limit")),
        "inspect_path": ToolSpec(("path",)),
        "list_children": ToolSpec(("path",), ("limit","offset")),
        "summarize_folder": ToolSpec(("path",)),
        "find_large_files": ToolSpec((), ("scope", "limit")),
        "retrieve_context": ToolSpec(("query",), ("scope", "limit")),
        "impact_analysis": ToolSpec(("path", "action")),
        "review_deletion": ToolSpec(("path",), ("offset", "limit")),
        "search_files": ToolSpec((), ("query","scope","kind","extension","extensions","media_type","category","file_types","minimum_bytes","maximum_bytes","minimum_size","maximum_size","modified_before","modified_after","changed_within_days","unchanged_for_days","after_date","before_date","sort","limit","offset")),
        "drive_overview": ToolSpec(()),
        "find_duplicates": ToolSpec((), ("scope","limit")),
        "find_references": ToolSpec(("query",), ("scope","limit")),
        "cleanup_candidates": ToolSpec((), ("scope","limit")),
        "report_fact": ToolSpec(("field",),("path","final")),
    }

    _SPECS["semantic_search"]=ToolSpec(("query",),tuple(key for key in _SPECS["search_files"].optional if key!="query")+("reference_path",))

    def __init__(self, evidence: ScanEvidence | None, index: DriveIndex | None) -> None:
        self.evidence = evidence
        self.index = index
        self.analytics_index = index
        self.focus=[]
        self.subject_scope=[]
        self._uninstall_actions={}
        self._children_cache={}
        self._cleanup_cache=None
        self._cleanup_blocked_paths=()
        self._scoped_cleanup_cache={}
        self.scan_changes = None
        self.semantic = None

    def cleanup_suggestions(self, scope=None, limit=12, *, cache_only=False):
        if not self.evidence or not self.evidence.result.sizes_complete:
            return []
        from .sensitive_store import SensitiveStore, VolumeIdentityMismatch

        result = self.evidence.result
        if result.volume.volume_guid is not None:
            from ..platform.windows.volume_identity import volume_guid
            if volume_guid(result.volume.drive) != result.volume.volume_guid:
                return []
        root = result.volume.drive + '\\'
        scope_entry = self.evidence.inspect(scope) if scope else None
        if scope_entry is not None and 'error' in scope_entry:
            return []
        registrations, _ = review_service_snapshot(self.evidence)
        try:
            catalog, _ = catalog_snapshot(SensitiveStore(), result.volume)
        except VolumeIdentityMismatch:
            return []
        blocked = {path for path, *_ in registrations if self.evidence.within(path, root)}
        blocked.update(row['path'] for row in catalog if self.evidence.within(row['path'], root)
                       and row.get('identity_status') not in {'unbound_legacy', 'unverified_volume'}
                       and self._removal_assessment(row['path'])['category'] != 'container_review_children')
        if not windows_system_path(root, include_ancestors=True):
            blocked.update(app['location'] for app in self.evidence._installed_applications(full=True)
                           if app.get('location') and self.evidence.within(app['location'], root))
        protected_paths = tuple(sorted(blocked))
        if self._cleanup_blocked_paths != protected_paths:
            # Retain unaffected suggestions when new restrictions arrive.
            if self._cleanup_cache is not None and set(self._cleanup_blocked_paths) <= blocked:
                self._cleanup_cache = [
                    item for item in self._cleanup_cache
                    if not any(self.evidence.within(item.path, path) or self.evidence.within(path, item.path)
                               for path in protected_paths)
                ]
            else:
                self._cleanup_cache = None
            self._scoped_cleanup_cache.clear()
            self._cleanup_blocked_paths = protected_paths
        if cache_only:
            items = find_cleanup_suggestions(
                result, limit=None, minimum=1, scope=scope, scope_frn=scope_entry['frn'] if scope_entry else None,
                blocked_paths=protected_paths, cache_only=True)
            return [s for s in items if not self.scan_changes or not self.scan_changes.affected(s.path)][:limit]
        if scope is None or ntpath.normcase(ntpath.normpath(scope)) == ntpath.normcase(root):
            if self._cleanup_cache is None:
                self._cleanup_cache = find_cleanup_suggestions(result, limit=None, blocked_paths=protected_paths)
            items = self._cleanup_cache
        else:
            key = scope_entry['frn']
            if key not in self._scoped_cleanup_cache:
                if len(self._scoped_cleanup_cache) >= 32:
                    self._scoped_cleanup_cache.clear()
                self._scoped_cleanup_cache[key] = find_cleanup_suggestions(
                    result, limit=None, scope=scope_entry['path'], scope_frn=key, blocked_paths=protected_paths)
            items = self._scoped_cleanup_cache[key]
        return [s for s in items if not self.scan_changes or not self.scan_changes.affected(s.path)][:limit]

    def accepts_scope(self, name: str) -> bool:
        spec = self._SPECS.get(name)
        return spec is not None and 'scope' in spec.optional

    def validate(self, name: str, arguments: dict) -> None:
        if not isinstance(arguments,dict):
            raise ValueError('Tool arguments must be an object.')
        if name not in self._SPECS:
            raise ValueError(f"Unknown tool: {name}")
        spec = self._SPECS[name]
        missing = [key for key in spec.required if key not in arguments]
        if missing:
            raise ValueError(f"Missing required arguments for {name}: {', '.join(missing)}")
        allowed = set(spec.required) | set(spec.optional)
        extra = [key for key in arguments if key not in allowed]
        if extra:
            raise ValueError(f"Unexpected arguments for {name}: {', '.join(extra)}")
        for key,value in arguments.items():
            if key=='final':
                if type(value) is not bool:raise ValueError('final must be a boolean.')
            elif key in {'changed_within_days','unchanged_for_days'}:
                if type(value) is not int or not 1<=value<=365000:raise ValueError('Invalid day range.')
            elif key=='extension':
                if not isinstance(value,str) or not re.fullmatch(r'\.[\w+-]+',value):raise ValueError('Supply one literal dot suffix in extension; use extensions/file_types for a union.')
            elif key=='extensions':
                if not isinstance(value,list) or not 1<=len(value)<=64 or any(not isinstance(ext,str) or not re.fullmatch(r'\.[\w+-]+',ext) for ext in value):
                    raise ValueError('Invalid extension list.')
            elif key=='file_types':
                if not isinstance(value,list) or not 1<=len(value)<=64 or any(not isinstance(item,str) or not (item.casefold() in FILE_CATEGORIES or re.fullmatch(r'\.[\w+-]+|[a-z0-9!#$&^_.+-]+/(?:[a-z0-9!#$&^_.+-]+|\*)',item,re.I)) for item in value):
                    raise ValueError('Supply categories, literal suffixes or MIME types in file_types.')
            elif key=='category':
                if not isinstance(value,str) or value not in FILE_CATEGORIES:
                    raise ValueError('Unknown file category. Supply explicit extensions instead.')
            elif key=='media_type':
                if not isinstance(value,str) or not re.fullmatch(r'[a-z0-9!#$&^_.+-]+/(?:[a-z0-9!#$&^_.+-]+|\*)',value,re.I):
                    raise ValueError('Invalid MIME type.')
            elif key in {'limit','offset','minimum_bytes','maximum_bytes','modified_before','modified_after'}:
                if type(value) is not int or value < 0 or value>2**63-1 or key=='limit' and not 1 <= value <= 20:
                    raise ValueError(f'Invalid numeric argument: {key}')
            elif not isinstance(value,str) or not value.strip() or len(value)>(32767 if key in {'path','scope'} else 1000):
                raise ValueError(f'Invalid text argument: {key}')
        if arguments.get('kind','any') not in {'any','file','folder'} or arguments.get('sort','largest') not in {'largest','smallest','recent','oldest','name'}:
            raise ValueError('Invalid kind or sort.')
        bounds={key:arguments[key] for key in ('minimum_bytes','maximum_bytes') if key in arguments}
        for key,target,lower in [('minimum_size','minimum_bytes',True),('maximum_size','maximum_bytes',False)]:
            if key in arguments:
                if target in bounds: raise ValueError('Supply one representation for each size bound.')
                bounds[target]=size_bound(arguments[key],lower=lower)
        if bounds.get('maximum_bytes') is not None and bounds.get('minimum_bytes',0)>bounds['maximum_bytes']:
            raise ValueError('The requested size bounds conflict.')
        for key in ('after_date','before_date'):
            if key in arguments: datetime.strptime(arguments[key],'%Y-%m-%d')
        if 'field' in arguments and arguments['field'] not in FACT_FIELDS:
            raise ValueError('Invalid fact field.')
        if self.evidence:
            for key in ('path','scope','reference_path'):
                if key in arguments and 'error' in self.evidence.inspect(arguments[key]):
                    raise ValueError('Path must exist in the current scan.')

    def definitions(self) -> list:
        """Small native tool descriptions; the model chooses meaning, code validates arguments."""
        fields = {'reference_path':{'type':'string','description':'For similarity to an existing item, use its supplied literal path ref or the verified current focus path. Never guess a path.'},'path':{'type':'string'},'scope':{'type':'string'},'query':{'type':'string'},
                  'action':{'type':'string'},
                  'field':{'type':'string','enum':FACT_FIELDS},
                  'final':{'type':'boolean','description':'true ONLY if this fact fully answers the question; false if advice or explanation is also needed.'},
                  'limit':{'type':'integer','minimum':1,'maximum':20},
                  'offset':{'type':'integer','minimum':0,'maximum':2**63-1},
                  'kind':{'type':'string','enum':['any','file','folder']},
                  'sort':{'type':'string','enum':['largest','smallest','recent','oldest','name']},
                  'extension':{'type':'string','minLength':1,'pattern':r'^\.[\w+-]+$','description':'One literal suffix, such as .mp4. Omit unused filters.'},
                  'extensions':{'type':'array','minItems':1,'maxItems':64,'items':{'type':'string','pattern':r'^\.[\w+-]+$'},'description':'Union of literal suffixes for a requested group.'},
                  'media_type':{'type':'string','pattern':r'^[a-zA-Z0-9!#$&^_.+-]+/([a-zA-Z0-9!#$&^_.+-]+|\*)$','description':'MIME family or subtype, such as video/*, image/* or audio/*. Matches recognized suffixes, not inspected contents.'},
                  'category':{'type':'string','enum':list(FILE_CATEGORIES),'description':'documents includes word-processing, PDF, presentations, spreadsheets, text and ebooks; extensionless means files with no filename suffix; other categories are narrower. Explicit extensions support other formats.'},
                  'file_types':{'type':'array','minItems':1,'maxItems':64,'items':{'type':'string','minLength':1},'description':'Union of categories, MIME types and literal suffixes, for example [documents, video/*, .blend]. Use for mixed type requests.'},
                  'maximum_bytes':{'type':'integer','minimum':0},
                  'minimum_size':{'type':'string','minLength':1,'description':'Copy a literal lower size bound and units, such as >25 KB. No arithmetic. App KB/MB/GB units use powers of 1024.'},
                  'maximum_size':{'type':'string','minLength':1,'description':'Copy a literal upper size bound and units, such as <10 KB. No arithmetic.'},
                  'minimum_bytes':{'type':'integer'},'modified_before':{'type':'integer','description':'Unix seconds'},
                  'modified_after':{'type':'integer','description':'Unix seconds'}}
        fields.update({key:{'type':'integer','minimum':1} for key in ('changed_within_days','unchanged_for_days')})
        for value in fields.values():
            if value.get('type')=='string': value.setdefault('minLength',1)
        fields.update({key:{'type':'string'} for key in ('after_date','before_date')})
        descriptions={
            'report_fact':'Look up size/date/count or drive_capacity. Set final=true ONLY for a pure fact question, never cleanup/impact advice or a ranked-item question. Omit path for one selected item, or for drive_capacity. size=item disk space; logical_size=item data size; drive_capacity=LIVE whole-drive total/used/free/percent, not scanned file totals; modified=last change; counts recursive unless direct_*.',
            'inspect_path':'Inspect a verified item before advice: nested tree, file types, metadata, purpose clues and ownership evidence. Partial coverage never proves safety.',
            'semantic_search':'Find local candidates by meaning, purpose, synonyms or similarity. query is a natural description, not a filename-only term. Enforce scope/type/size/date filters. Results are ranked candidates based on metadata and approved excerpts, not identity, content verification or deletion safety.',
            'search_files':'Find local files/folders by short subject name, type, size or dates, including when nothing is selected. For broad media use media_type (video/*, image/* or audio/*). extension is one string suffix; extensions is a list of suffixes. Omit unused filters. For rankings use kind=file/folder, sort=largest and the requested limit; never substitute scope totals. Dates use day ranges or ISO after_date/before_date (YYYY-MM-DD, UTC). Never use the whole question as query.',
            'review_deletion':'Read-only deletion-impact review of a verified path and its direct children, on any drive. Includes sensitive parent/descendant context and uncatalogued contents with roles and consequences. Use next_offset for remaining entries and the nested folder path for deeper review. Never grants deletion safety.',
            'impact_analysis':'Add evidence about a verified item and a proposed action. References are clues, not verified runtime dependencies. System-volume items also include Windows-specific assessment.',
            'list_children':'Page through retained direct children using offset and limit. Follow next_offset for more; inspect returned paths before change advice.',
            'drive_overview':'Get whole-drive counts and size totals.',
            'search_content':'File contents are unavailable. Search names, paths, or metadata meaning instead.',
            'find_references':'Find text that mentions a filename or identifier. Matches are clues, not verified runtime dependencies.',
            'find_duplicates':'Find possible duplicates by measured size. File contents are not compared.',
            'cleanup_candidates':'Get existing cleanup items in their original order, plus separate optional application uninstall reviews. Never delete application folders directly.'}
        query_descriptions={
            'semantic_search':'Natural-language meaning or purpose to retrieve, without scope/type/size/date clauses already supplied as filters.',
            'search_files':'A literal filename or name fragment explicitly requested, such as invoice or report.pdf. Omit for file-type/category requests; never repeat PDF, images, videos, documents or another type label as a filename query.',
            'search_content':'File contents are unavailable.'}
        return [{'type':'function','function':{'name':name,'description':description,
            'parameters':{'type':'object','properties':{key:({**fields[key],'description':query_descriptions[name]} if key=='query' and name in query_descriptions else fields[key]) for key in (*self._SPECS[name].required,*self._SPECS[name].optional)},
                          'required':list(self._SPECS[name].required),'additionalProperties':False}}}
                for name,description in descriptions.items()]

    def guide(self, *, brief=False):
        lines=[]
        for spec in self.definitions():
            function=spec['function'];schema=function['parameters']
            fields=[]
            for key,value in schema['properties'].items():
                kind='/'.join(value.get('enum',[])) or value['type']
                fields.append(key+('' if key in schema['required'] else '?')+':'+kind)
            description=function['description'].split('. ',1)[0] if brief else function['description']
            if brief:fields=[key+('' if key in schema['required'] else '?')+(':'+('/'.join(value['enum'])) if key in {'field','kind','sort'} and 'enum' in value else '') for key,value in schema['properties'].items()]
            lines.append(function['name']+'('+', '.join(fields)+'): '+description)
        return '\n'.join(lines)

    @staticmethod
    def _limit(value: object, default: int = 8) -> int:
        if value is None:
            return default
        try:
            return max(1, min(int(value), 50))
        except (TypeError, ValueError):
            return default

    def call(self, name: str, arguments: dict, *, search_totals=None) -> dict:
        changes = self.scan_changes
        if changes and changes.stale:
            path = arguments.get('path') if isinstance(arguments, dict) else None
            if path and changes.is_removed(path):
                return {'error': 'This item was removed after the scan. Refresh to inspect current contents.', 'path': path}
            if name == 'report_fact' and arguments.get('field') != 'drive_capacity':
                path = path or (self.focus[0] if len(self.focus) == 1 else None)
                if path and changes.affected(path):
                    return {'error': 'This scan measurement predates file changes. Refresh for a current measurement.'}
        result = self._call(name, arguments, search_totals=search_totals)
        if changes and changes.stale:
            def annotate(value):
                if isinstance(value, list):
                    return [annotate(item) for item in value]
                if isinstance(value, dict):
                    value = {key: annotate(item) for key, item in value.items()}
                    path = value.get('path')
                    if isinstance(path, str) and changes.affected(path):
                        value['scan_item_status'] = 'removed_after_scan' if changes.is_removed(path) else 'changed_after_scan'
                return value
            if not (name == 'report_fact' and arguments.get('field') == 'drive_capacity'):
                result = annotate(result)
            result = dict(result, scan_change_notice=changes.context())
        return result

    def _retained_similarity_preview(self, arguments, query, *, waiting=None):
        # Keep the user's scope, date, size and type filters. Before semantic
        # matches exist, names and format metadata can still support a preview.
        if not self.evidence:
            return {'error':'Scan a drive before looking for related files.'}
        reference=arguments.get('reference_path') or (query if ntpath.isabs(query) else None)
        filters = {key:value for key,value in arguments.items() if key not in {'query','reference_path'}}
        explicit_types = {'extension','extensions','file_types','category','media_type'} & filters.keys()
        comparison=query
        if reference:
            ref=self.evidence.inspect(reference)
            if 'error' in ref or (self.scan_changes and self.scan_changes.is_removed(reference)):
                return {'error':'The comparison item is not verified in the current scan.'}
            reference=ref['path']
            name=ntpath.basename(reference)
            query=ntpath.splitext(name)[0] if ref['kind']=='file' else name
            comparison=f'Name: {name}\nPath: {reference}\nKind: {ref["kind"]}'
            suffix=ntpath.splitext(name)[1].casefold()
            if not explicit_types and ref['kind']=='file' and re.fullmatch(r'\.[\w+-]+',suffix):
                filters['extension']=suffix
                explicit_types={'extension'}
        words = re.findall(r'[^\W_]+', query.casefold())
        families = []
        if not explicit_types and not set(words) & {'no','not','except','excluding','without'}:
            families = [family for family in FILE_CATEGORIES
                        if family in words or (family.endswith('s') and family[:-1] in words)]
        if families:
            filters['file_types'] = families
        type_preview = bool(families or explicit_types)
        type_words = {word for family in families for word in (family, family.rstrip('s'))}
        terms = tuple(dict.fromkeys(word for word in words if len(word)>2
                                    and word not in ScanEvidence._IGNORED and word not in type_words))[:8]
        if reference and type_preview:
            terms = ()
        if not terms and not type_preview:
            return {'error':'Give a filename, file type, or a few words from the file name to search this scan.'}
        page_size = filters.get('limit',8)
        offset = filters.get('offset',0)
        filters.update(limit=min(20,max(16,offset+page_size)), offset=0)
        page = self._call('search_files', filters, preview_terms=terms,
                          use_retained_scan=True, exclude_preview_path=reference)
        candidates = page.get('items',[])
        end = offset+page_size
        if candidates and self.semantic and not (self.scan_changes and self.scan_changes.stale):
            try:
                ranked=self.semantic.rank_preview(comparison,candidates,order=arguments.get('sort'))
            except RuntimeError:
                if self.semantic._query_cancel.is_set():
                    raise InterruptedError('Similarity search cancelled.')
            else:
                return {'items':ranked[offset:end],'candidates':ranked,'offset':offset,
                        'next_offset':end if end<len(ranked) else None,'preview_kind':'ranked shortlist',
                        'coverage':'Local similarity ranked '+str(len(ranked))+' candidates from verified names, paths and filters. '
                                   'Matches outside this shortlist may be missing.'}
        label = 'name or folder' if terms else 'file type'
        for row in candidates:
            row['match_sources'] = [label]
        end = offset+page_size
        coverage = ((waiting + ' ') if waiting else '') + (
            ' These files match the selected file types. Their relevance to your specific task is unverified.'
            if not terms else ' These files match words in their names or folders. Their contents and relevance are unverified.')
        coverage = coverage.strip()
        if page.get('total_matches',0) > len(candidates):
            coverage += ' This preview shows up to '+str(len(candidates))+' of '+str(page['total_matches'])+' scan matches.'
        return {'items':candidates[offset:end],'candidates':candidates,'offset':offset,
                'next_offset':end if end<len(candidates) else None, 'keyword_only':True,
                'preview_kind':label, 'coverage':coverage}

    def _call(self, name: str, arguments: dict, *, search_totals=None, preview_terms=(), use_retained_scan=False, exclude_preview_path=None) -> dict:
        self.validate(name, arguments)
        arguments = dict(arguments)
        if name == 'query_drive':
            if arguments['group_by'] != 'extension' or arguments['aggregate'] != 'allocated_bytes':
                raise ValueError('Unsupported storage comparison.')
            if not self.evidence or not self.index or self.scan_changes and self.scan_changes.stale:
                return {'error': 'A current scan and metadata index are required.'}
            result = self.evidence.result
            scope = arguments.get('scope') or result.volume.drive + '\\'
            if not self.evidence.within(scope, result.volume.drive + '\\'):
                raise ValueError('Choose a folder on the scanned drive.')
            item = self.evidence.inspect(scope)
            if item.get('kind') not in {'drive', 'folder'} or item.get('is_reparse_point'):
                return {'error': 'Choose a verified folder or drive.'}
            usage = self.index.extension_usage(result, item['path'], self._limit(arguments.get('limit')))
            if usage is None:
                return {'error': 'Wait for the current scan to finish indexing.'}
            groups, missing = usage
            lines = [f"Space by file extension in {item['path']}"]
            lines.extend(f"{row['extension'] or '(no extension)'}: {format_bytes(row['allocated_bytes'])}"
                         for row in groups)
            if missing:
                lines.append(f'Size unavailable for {missing} files.')
            return dict(scope=item['path'], groups=groups, unknown_sizes=missing,
                        answer='\n'.join(lines), read_only=True)
        if name=='report_fact':
            if not self.evidence: return {'error':'No scan loaded.'}
            if arguments['field']=='drive_capacity':
                from ..platform.windows.drives import get_disk_space
                drive=self.evidence.result.volume.drive
                try:total,used,free=get_disk_space(drive)
                except OSError:return {'error':'Windows could not read current capacity. An earlier measurement was not substituted.'}
                if min(total,used,free)<0 or used+free!=total:raise ValueError('Invalid Windows volume measurement.')
                percent=round(100*used/total,1) if total else None
                percent_text=f'{percent:.1f}%' if percent is not None else 'percentage unavailable'
                answer=f"{drive} capacity: {format_bytes(total)}. Used: {format_bytes(used)} ({percent_text}). Free: {format_bytes(free)}. Measured now by Windows."
                return self._record_fact(drive+'\\','drive_capacity',{'total_bytes':total,'used_bytes':used,'free_bytes':free,'used_percent':percent},
                                         answer,source='Windows volume measurement')
            if 'path' not in arguments:
                if len(self.focus)!=1: return {'error':'Supply a verified path, or select one item.'}
                arguments['path']=self.focus[0]
            item=self.evidence.inspect(arguments['path'])
            if 'error' in item: return item
            path=item['path'];field=arguments['field']
            if field in {'size','logical_size'}:
                value=item['allocated_display' if field=='size' else 'logical_display']
                data,space=item['logical_display'],item['allocated_display']
                answer=f'`{path}` uses {space} of disk space.'
                if data!=space and 'pending' not in {data,space}:
                    answer=f'`{path}` contains {data} of data and uses {space} of disk space.'
                if value=='pending': answer=f'The size of `{path}` is still being measured.'
            elif field=='modified':
                stamp=self.evidence.result.records[item['frn']].modified
                value=datetime.fromtimestamp(stamp,timezone.utc).date().isoformat() if stamp else None
                answer=f'`{path}` was last modified on {value} (UTC).' if value else f'The scan has no modification date for `{path}`.'
            elif field.startswith('direct_'):
                children=self.evidence.result.children.get(item['frn'],())
                value=sum(1 for frn in children if field=='direct_items' or
                          self.evidence.result.records[frn].is_directory==(field=='direct_folders'))
                answer=f'`{path}` contains {value:,} {field.removeprefix("direct_")} directly inside it.'
            else:
                counts=self.evidence.result.stats.get(item['frn'],(0,0,0))
                value=counts[{'items':0,'files':1,'folders':2}[field]]
                answer=f'There are {value:,} {field} in `{path}` and its subfolders.'
                if item['kind']=='file':answer=f'`{path}` is one file, so it has no contained files or folders.'
            if self.evidence.result.skipped_records and field in {'size','logical_size','files','folders','items'}:
                answer+=' These totals cover retained scan records.'
            if item['kind']!='file' and self.evidence.result.size_errors and field in {'size','logical_size'}:
                answer+=' Some sizes were unavailable, so this total can be lower than actual use.'
            return self._record_fact(path,field,value,answer,source='Retained scan',scan_time=self.evidence.result.scanned_at.isoformat())
        if self.evidence and name not in {'inspect_path','list_children','summarize_folder','impact_analysis','drive_overview'}:
            arguments.setdefault('scope', self.evidence.result.volume.drive+'\\')
        if name == 'drive_overview':
            if not self.evidence: return {'error':'No scan loaded.'}
            overview=self.evidence.overview()
            if self.analytics_index:
                overview=self._record_fact(self.evidence.result.volume.drive+'\\','scan_overview',overview,'',
                    source='Retained scan',scan_time=self.evidence.result.scanned_at.isoformat())['value']
            overview['allocated_display']=format_bytes(overview['allocated_bytes']) if overview['allocated_bytes'] is not None else 'pending'
            return overview
        if name == 'cleanup_candidates':
            if not self.evidence:
                return {'items':[]}
            scope=arguments['scope']
            return self._cleanup_candidates(scope, arguments.get('limit', 8))

        if name == 'find_duplicates':
            return self.index.possible_duplicates(arguments['scope'],arguments.get('limit',5)) if self.index else {'groups':[],'warning':'Index is still being built. No content comparison was performed.'}
        if name == 'find_references':
            name='search_content'
        if name in {'search_files','semantic_search'}:
            semantic_args = dict(arguments) if name=='semantic_search' else None
            if name=='semantic_search' and (not self.index or not self.semantic):
                return self._retained_similarity_preview(arguments, arguments['query'])
            if 'category' in arguments:
                group=set(category_extensions(arguments.pop('category')))
                if arguments.get('extensions'): group.intersection_update(ext.casefold() for ext in arguments['extensions'])
                # Internal suffix sets may contain the empty suffix for extensionless files.
                category_types=group
            else: category_types=None
            if 'file_types' in arguments:
                union=set()
                for selector in arguments.pop('file_types'):
                    selector=selector.casefold()
                    union.update(category_extensions(selector) if selector in FILE_CATEGORIES else mime_extensions(selector) if '/' in selector else (selector.casefold(),))
                if category_types is not None: union.intersection_update(category_types)
                category_types=union
            for key,target,lower in [('minimum_size','minimum_bytes',True),('maximum_size','maximum_bytes',False)]:
                if key in arguments:
                    if target in arguments: raise ValueError('Supply one representation for each size bound.')
                    arguments[target]=size_bound(arguments.pop(key),lower=lower)
            self.validate(name,arguments)
            types = set(mime_extensions(arguments['media_type'])) if arguments.get('media_type') else None
            extensions = {ext.casefold() for ext in arguments['extensions']} if arguments.get('extensions') else None
            if category_types is not None: extensions=category_types if extensions is None else category_types & extensions
            for key,target in [('changed_within_days','modified_after'),('unchanged_for_days','modified_before')]:
                if key in arguments:arguments[target]=int(time.time()-arguments.pop(key)*86400)
            for key,target in [('after_date','modified_after'),('before_date','modified_before')]:
                if key in arguments:
                    arguments[target]=int(datetime.strptime(arguments.pop(key),'%Y-%m-%d').replace(tzinfo=timezone.utc).timestamp())
            if arguments.get('modified_after') and arguments.get('modified_before') and arguments['modified_after']>=arguments['modified_before']:
                raise ValueError('The requested date bounds conflict.')
            if name=='semantic_search':
                if self.scan_changes and self.scan_changes.stale:return {'error':'Refresh the scan before similarity search; files changed after the retained scan.'}
                filters=dict(arguments);query=filters.pop('query')
                reference_path=filters.pop('reference_path',None)
                if reference_path or ntpath.isabs(query):
                    reference=self.evidence.inspect(reference_path or query)
                    if 'error' in reference:return {'error':'The similarity reference is not verified in the current scan.'}
                    query=reference['path']
                if extensions is not None:filters['extensions']=sorted(extensions)
                if self.semantic.state.get('state')!='ready':
                    if not ntpath.isabs(query):
                        keywords=self.semantic.keyword_preview(query,reason='',**filters)
                        candidates=[entry for row in keywords['candidates'][:16]
                                    if (entry:=self._indexed_item(row)) and not (row.get('text_keyword') and entry.get('is_reparse_point'))]
                        if candidates:
                            try:
                                ranked=self.semantic.rank_preview(query,candidates,order=filters.get('sort'))
                            except RuntimeError:
                                if self.semantic._query_cancel.is_set():
                                    raise InterruptedError('Similarity search cancelled.')
                                offset=filters.get('offset',0)
                                end=offset+filters.get('limit',8)
                                return {'items':candidates[offset:end],'candidates':candidates,'offset':offset,
                                        'next_offset':end if end<len(candidates) else None,'keyword_only':True,
                                        'coverage':'Similarity ranking was unavailable. These are name, folder path, or approved-text matches.'}
                            else:
                                offset=filters.get('offset',0)
                                end=offset+filters.get('limit',8)
                                return {'items':ranked[offset:end],'candidates':ranked,'offset':offset,
                                        'next_offset':end if end<len(ranked) else None,'preview_kind':'ranked shortlist',
                                        'coverage':'Local similarity ranked a shortlist from name, folder path, and approved-text matches. '
                                                   'Matches outside this shortlist may be missing.'}
                    preview=self._retained_similarity_preview(semantic_args,query)
                    if preview.get('items') or ntpath.isabs(query) or self.semantic.state.get('state')=='on_demand':
                        return preview
                filters['excluded_paths']=tuple(self.scan_changes.removed.values()) if self.scan_changes else ()
                try:
                    result = self.semantic.search(query, **filters)
                except InterruptedError:
                    raise
                except (RuntimeError, sqlite3.Error) as exc:
                    if self.semantic._query_cancel.is_set():
                        raise InterruptedError('Similarity search cancelled.') from exc
                    reason = ('Similarity search took too long for this scope. Try a smaller folder or a file type.'
                              if getattr(exc, 'sqlite_errorcode', None) == sqlite3.SQLITE_INTERRUPT
                              else 'Similarity matches are temporarily unavailable.')
                    try:
                        result = self.semantic.keyword_preview(query, reason=reason, **filters)
                    except sqlite3.Error:
                        return {'error':reason + ' You can still search by filename or file type.'}
                if 'error' in result:
                    return result
                if not result['items'] and (result.get('keyword_only') or self.semantic.state.get('state')!='ready'):
                    return self._retained_similarity_preview(semantic_args, query,
                        waiting='A similarity match is unavailable for this search yet.')
                def verify(row):
                    entry = self._indexed_item(row)
                    if not entry or (row.get('text_keyword') and entry.get('is_reparse_point')):
                        return None
                    return {**entry, **{key:row[key] for key in ('similarity','match_sources','snippet','semantic_basis') if key in row}}
                if result.get('keyword_only'):
                    # Validate the saved preview too, including later pages.
                    candidates = [entry for row in result['candidates'] if (entry:=verify(row))]
                    offset = filters.get('offset',0)
                    end = offset + filters.get('limit',8)
                    result.update(candidates=candidates, items=candidates[offset:end],
                                  next_offset=end if end<len(candidates) else None)
                else:
                    result['items'] = [entry for row in result['items'] if (entry:=verify(row))]
                return result
            if self.index and not use_retained_scan:
                limit=arguments.get('limit',8);offset=arguments.get('offset',0)
                filters={**arguments,'limit':limit,'include_count':True,
                         'excluded_paths':tuple(self.scan_changes.removed.values()) if self.scan_changes else ()}
                if extensions is not None: filters['extensions']=sorted(extensions)
                rows=self.index.search_metadata(**filters, totals=search_totals)
                total=rows[0]['total_matches'] if rows else 0
                unknown=rows[0]['unknown_sizes'] if rows else 0
                if not rows and offset:
                    if search_totals is not None:
                        total,unknown=search_totals
                    else:
                        first=self.index.search_metadata(**{**filters,'offset':0,'limit':1})
                        if first: total,unknown=first[0]['total_matches'],first[0]['unknown_sizes']
                if not rows and not offset and len(arguments.get('query',''))>4:
                    candidates={}
                    for word in arguments['query'].split()[:4]:
                        if len(word)<4: continue
                        for row in self.index.search_metadata(**{**filters,'query':word[:4]}):
                            candidates[row['path']]=row
                    if candidates:
                        return {'items':[self._indexed_item(row) for row in list(candidates.values())[:8]],
                                'match_type':'related name candidates, not exact matches',
                                'instruction':'Ask the user to choose; these are not verified exact-name matches.'}
                items=[self._indexed_item(row) for row in rows]
                return {'items':items,'exact_paths':[row['path'] for row in items if row.get('path') and arguments.get('query') and
                    ntpath.basename(row['path']).casefold()==arguments['query'].casefold()],
                    'total_matches':total,'unknown_sizes':unknown,
                    'offset':offset,'next_offset':offset+len(items) if offset+len(items)<total else None,
                    'partial':bool(offset or offset+len(items)<total)}
            # Search the current scan while the persistent index is being
            # saved. Filter the cheap record fields before reconstructing paths.
            if not self.evidence:
                return {'items': [], 'total_matches':0, 'unknown_sizes':0, 'next_offset':None}
            result = self.evidence.result
            scope = ntpath.normcase(ntpath.normpath(arguments['scope'])).rstrip('\\')
            prefix = scope + '\\'
            kind = arguments.get('kind', 'any')
            query = arguments.get('query', '').casefold()
            extension = arguments.get('extension', '').casefold()
            suffix_filter = {extension} if extension else None
            for group in (extensions, types):
                if group is not None:
                    suffix_filter = set(group) if suffix_filter is None else suffix_filter & group
            minimum = arguments.get('minimum_bytes')
            maximum = arguments.get('maximum_bytes')
            before = arguments.get('modified_before', 0)
            after = arguments.get('modified_after', 0)
            order = arguments.get('sort', 'largest')
            by_date = order in {'oldest', 'recent'}
            offset = arguments.get('offset', 0)
            limit = arguments.get('limit', 8)
            total = unknown = 0
            drive_scope = scope == ntpath.normcase(result.volume.drive)
            changes = self.scan_changes if self.scan_changes and self.scan_changes.stale else None
            excluded = ntpath.normcase(exclude_preview_path) if exclude_preview_path else None

            def scoped_records():
                if drive_scope:
                    yield from result.records.values()
                    return
                parent = self.evidence.inspect(arguments['scope'])
                if parent.get('kind') != 'folder':
                    return
                pending = list(result.children.get(parent['frn'], ()))
                seen = {parent['frn']}
                while pending:
                    frn = pending.pop()
                    if frn in seen:
                        continue
                    seen.add(frn)
                    if frn in result.records:
                        yield result.records[frn]
                        pending.extend(result.children.get(frn, ()))

            def candidates():
                nonlocal total, unknown
                for record in scoped_records():
                    if record.frn == result.root_frn:
                        continue
                    directory = record.is_directory
                    if kind != 'any' and directory != (kind == 'folder'):
                        continue
                    if (extensions is not None or types is not None) and directory:
                        continue
                    if suffix_filter is not None:
                        name = record.name
                        dot = name.rfind('.')
                        suffix = (ntpath.splitext(name)[1] if name.startswith('.') else name[dot:] if dot>0 else '')
                        if suffix.casefold() not in suffix_filter:
                            continue
                    if query or preview_terms:
                        folded_name = record.name.casefold()
                        if query and query not in folded_name:
                            continue
                    modified = record.modified or 0
                    if (by_date and modified <= 0) or (before and not 0 < modified < before) or (after and modified < after):
                        continue
                    if directory:
                        size = result.directory_sizes.get(record.frn, (0,0))[1] if result.sizes_complete else None
                    else:
                        size = record.allocated_size if record.size_ready and not record.size_error else None
                    if (minimum is not None and (size is None or size < minimum)
                            or maximum is not None and (size is None or size > maximum)
                            or order == 'smallest' and size is None):
                        continue
                    path = result.path_for(record.frn)
                    if not path or (excluded and ntpath.normcase(path)==excluded):
                        continue
                    if not drive_scope and not ntpath.normcase(path).startswith(prefix):
                        continue
                    if changes and changes.is_removed(path):
                        continue
                    folded = path.casefold()
                    relevance = 0
                    if preview_terms:
                        relative = folded[len(prefix):]
                        relevance = sum(2 if term in record.name.casefold() else int(term in relative)
                                        for term in preview_terms)
                        if not relevance:
                            continue
                    if order == 'name':
                        key = (record.name.casefold(), folded, path)
                    elif by_date:
                        key = (modified if order == 'oldest' else -modified, folded, path)
                    else:
                        value = size or 0
                        key = (size is None, value if order == 'smallest' else -value, folded, path)
                    total += 1
                    unknown += size is None
                    yield (-relevance, *key) if preview_terms else key, record

            ranked = heapq.nsmallest(offset+limit, candidates(), key=lambda row: row[0])
            items = []
            for _, record in ranked[offset:offset+limit]:
                entry = self.evidence._entry(record)
                entry['modified_time'] = record.modified or None
                entry['modified_date'] = datetime.fromtimestamp(record.modified,timezone.utc).date().isoformat() if record.modified else 'unknown'
                items.append(entry)
            more = offset+limit < total
            return {'items':items,'total_matches':total,'unknown_sizes':unknown,'offset':offset,
                    'next_offset':offset+limit if more else None,'partial':bool(offset or more),
                    'index_status':'building','coverage':'Searched the current retained scan.'}


        if name == "inspect_path":
            if not self.evidence: return {"error":"No scan loaded."}
            entry=self.evidence.inspect(arguments['path'])
            if 'error' not in entry:
                entry['tree_evidence']=self.evidence.tree_summary(entry['path'])
                entry['tree_access']={'source':'Current retained hierarchy','all_retained_descendants_retrievable':True,
                    'method':'list_children with next_offset; search_files with scope, filters and offset',
                    'limits':'Bounded summaries cover retained records. Unfollowed links are not reconstructed.'}
                if entry['kind']!='file':
                    summary=self.evidence.folder_summary(entry['path'])
                    entry['largest_direct_children']=summary.get('largest_direct_children',[])
                    entry['direct_contents']={key:summary[key] for key in ('direct_files','direct_folders','subtree_counts') if key in summary}
                entry['purpose_evidence']=self.evidence.role_evidence(entry['path'])
                entry['known_location']=describe(entry['path'])
                parent=self.evidence.result.records[entry['frn']].parent_frn
                seen={entry['frn']};nearby=[]
                # ponytail: three ancestors and six names per kind, not an unbounded tree dump.
                # The model can inspect another level when this neighbourhood is insufficient.
                for _ in range(3):
                    if parent in seen or parent==self.evidence.result.root_frn or parent not in self.evidence.result.records:break
                    seen.add(parent)
                    children=[self.evidence.result.records[n] for n in self.evidence.result.children.get(parent,())]
                    nearby.append({'path':self.evidence.result.path_for(parent),'total_children':len(children),
                        'files':[r.name for r in children if not r.is_directory][:6],
                        'folders':[r.name for r in children if r.is_directory][:6]})
                    parent=self.evidence.result.records[parent].parent_frn
                if nearby:entry['parent_context']=nearby
                assessment=self._windows_assessment(entry)
                if assessment:entry['windows_assessment']=assessment
            return entry

        if name == "list_children":
            if not self.evidence:return {'items':[],'error':'No scan loaded.'}
            parent=self.evidence.inspect(arguments['path'])
            if 'error' in parent:return parent
            if parent.get('is_reparse_point'):return {'items':[],'coverage':'Linked contents were not followed.'}
            frn=parent['frn']
            if frn not in self._children_cache:
                if len(self._children_cache)>=32:self._children_cache.clear()
                self._children_cache[frn]=tuple(sorted(self.evidence.result.children.get(frn,()),
                    key=lambda n:(self.evidence.result.records[n].name.casefold(),n)))
            children=self._children_cache[frn];offset=arguments.get('offset',0);limit=arguments.get('limit',8)
            items=[self.evidence._entry(self.evidence.result.records[n]) for n in children[offset:offset+limit]]
            more=offset+len(items)<len(children)
            return {'items':items,'total_children':len(children),'offset':offset,'next_offset':offset+len(items) if more else None,
                    'partial':bool(offset or more),'coverage':'Page of retained direct children; no live content/dependency check.'}

        if name == "summarize_folder":
            if self.index:
                return self.index.summarize_folder(arguments["path"])
            if self.evidence:
                return self.evidence.folder_summary(arguments["path"])
            return {"error": "No scan loaded."}

        if name == "find_large_files":
            if self.index:
                return {"items": self.index.find_large_files(scope=arguments.get("scope"), limit=self._limit(arguments.get("limit"), 8))}
            if self.evidence:
                return self.evidence.largest("files", self._limit(arguments.get("limit"), 8), scope=arguments.get("scope"))
            return {"items": []}

        if name == "search_names":
            if self.index:
                return {"items": self.index.search_names(arguments["query"], scope=arguments.get("scope"), limit=self._limit(arguments.get("limit"), 8))}
            if self.evidence:
                return self.evidence.search(arguments["query"], self._limit(arguments.get("limit"), 8))
            return {"items": []}

        if name == "search_content":
            return {"items": [], "warning": "SAGE searches names and paths without reading file contents."}

        if name == "retrieve_context":
            if self.index:
                return self.index.retrieve_context(arguments["query"], scope=arguments.get("scope"), limit=self._limit(arguments.get("limit"), 8))
            return {"items": [], "content_matches": [], "citations": []}

        if name == 'review_deletion':
            if not self.evidence:
                return {'error': 'No scan loaded.', 'read_only': True}
            return self.deletion_contents_review(arguments['path'], offset=arguments.get('offset', 0),
                                                limit=arguments.get('limit', 20))

        if name == "impact_analysis":
            if self.index:
                result=self.index.impact_analysis(arguments["path"], arguments["action"])
            else:result={"path": arguments["path"], "action": arguments["action"], "read_only": True, "risk": "unknown"}
            entry=self.call('inspect_path',{'path':arguments['path']})
            if entry.get('windows_assessment'):result['windows_assessment']=entry['windows_assessment']
            result['contents_review'] = self.deletion_contents_review(arguments['path'])
            return result

        raise ValueError(f"Unsupported tool: {name}")

    def deletion_contents_review(self, scope, *, offset=0, limit=24, include_ranked=False, store=None,
                                 exclude_kept=False, all_entries=False, apps=None, services=None,
                                 cleanup_candidates=None, cancelled=lambda: False, on_status=None,
                                 cache_candidates_only=False, shortlist=False):
        from .deletion_review import review_contents
        from .sensitive_store import SensitiveStore
        if cleanup_candidates is None:
            cleanup_candidates = self.cleanup_suggestions(scope, limit=None) if include_ranked else ()
        return review_contents(self.evidence, scope, self._removal_assessment,
                               apps=apps, services=services, cancelled=cancelled, on_status=on_status,
                               store=store if store is not None else SensitiveStore(),
                               changes=self.scan_changes, offset=offset, limit=limit,
                               include_ranked=include_ranked, exclude_kept=exclude_kept, all_entries=all_entries,
                               cleanup_candidates=cleanup_candidates, cache_candidates_only=cache_candidates_only,
                               shortlist=shortlist)

    def _cleanup_candidates(self, scope, limit, *, full_apps=False, unified=False):
        items = self.cleanup_suggestions(scope, limit)
        root = self.evidence.result.volume.drive + '\\'
        apps = (self._optional_applications(scope, None if full_apps else limit, include_protected=full_apps)
                if windows_system_path(root, include_ancestors=True) else [])
        return {'items': [{'path': item.path, 'space': format_bytes(item.allocated),
                           'reason': item.reason, 'conditions': item.title}
                          for item in items if self.evidence.within(item.path, scope)],
                'read_only': True, 'optional_applications': apps,
                'application_coverage': 'Apps without a verified install folder may be missing.',
                'contents_review': self.deletion_contents_review(scope, include_ranked=full_apps, all_entries=unified)}

    def drive_assessment(self):
        """Snapshot existing read-only evidence; no scan, action or AI call."""
        if not self.evidence:return {'error':'Scan a drive before assessing it.'}
        if self.scan_changes and self.scan_changes.stale:
            return {'error':'Files changed after this scan. Refresh the scan before assessing the drive.'}
        root=self.evidence.result.volume.drive+'\\'
        overview=self.call('drive_overview',{})
        capacity=self.call('report_fact',{'field':'drive_capacity','final':False})
        item=self.call('inspect_path',{'path':root})
        unified = windows_system_path(root, include_ancestors=True)
        cleanup=self._cleanup_candidates(root, 8, full_apps=True, unified=unified)
        lines=[f'**Verified findings for `{root}`**',capacity.get('answer') or capacity.get('error','Capacity unavailable.')]
        lines.append(f"Retained scan: {overview['files']:,} files and {overview['folders']:,} folders.")
        if overview.get('allocated_bytes') is not None:
            lines.append(f"Measured file allocation: {format_bytes(overview['allocated_bytes'])}; this is distinct from live volume usage.")
        else:lines.append('File-size measurements are not complete yet.')
        children=item.get('largest_direct_children',[])[:8]
        if children:
            lines.append('\nLargest direct items by measured disk allocation:')
            for number, row in enumerate(children, 1):
                path = row['path']
                known = describe(path) if number <= 3 and windows_system_path(root, include_ancestors=True) else None
                purpose = f" — {known['what']}" if known and not known.get('inside') else ''
                lines.append(f"{number}. `{path}` ({row.get('allocated_display', 'size unavailable')}){purpose}")
        apps = cleanup['optional_applications']
        contents = cleanup['contents_review']
        if 'error' in contents:
            return {'error': contents['error']}
        options = assessed_options(contents, include_review=unified)
        contents.update(removal_options=options, removal_offset=0, separate_listing=True, unified=unified)
        lines.extend(removal_option_page(options, unified=unified))
        if not options:
            lines.append('No removal options were identified in this scan.')
        else:
            if unified:
                lines.append('Needs review means SAGE found no verified removal method for that entry.')
            lines.append('Sizes show measured disk use. Some entries overlap, and the space you can free depends on what you remove.')
        protected = [row for row in apps if row.get('action') == 'review_dependency']
        contents['protected_apps'] = protected
        if not windows_system_path(root, include_ancestors=True):
            lines.append('Installed software, registered services and folders with program files are excluded from cleanup on this drive.')
        # The model explains the verified findings without controlling pagination.
        cleanup = {**cleanup, 'optional_applications': apps[:8], 'registered_review_count': len(apps)}
        if overview.get('size_errors'):lines.append(f"{overview['size_errors']:,} file sizes are unavailable.")
        lines.append('Live used capacity cannot be explained solely by the sampled largest items. The retained hierarchy and Windows volume usage measure different things.')
        lines.append('Ownership, active use, dependencies and backups are not established by scan metadata.')
        return {'summary':'\n\n'.join(lines),'evidence':{'overview':overview,'capacity':capacity,'hierarchy':item,'cleanup':cleanup}}

    def literal_reference(self,question):
        """Prove a simple literal entity before allowing a general definition."""
        if not self.evidence:return None
        name=self.evidence.literal_subject(question)
        if not name:
            words=list(re.finditer(r'[^\W_]+',question[:2000]))
            if words and all(word.group().casefold() in self.evidence._IGNORED for word in words[:-1]):
                name=words[-1].group()
        if not name or len(name)>255:return None
        candidates=[name]
        words=list(re.finditer(r'[^\W_]+',name));end=len(words)
        while end and words[end-1].group().casefold() in self.evidence._IGNORED:end-=1
        if end and end<len(words):candidates.append(name[:words[end-1].end()].strip())
        # Informal interrogative contractions can omit the apostrophe. Derive
        # the base from existing question vocabulary, never from a folder name.
        # Original full-name candidates stay first and every alternative must
        # still resolve to current scan metadata; this is not intent routing.
        for value in list(candidates):
            edge=re.match(r'([^\W_]+)\s+(.+)',value,re.UNICODE)
            if edge:
                word=edge[1].casefold()
                if word.endswith('s') and len(word)>3 and word[:-1] in self.evidence._IGNORED:
                    candidates.append(edge[2])
        # The full spelling wins before any question vocabulary is trimmed.
        for candidate in dict.fromkeys(candidates):
            for row in self.evidence.loose_folders(candidate,limit=None):
                if self.scan_changes and self.scan_changes.is_removed(row['path']):continue
                # Identity proof needs scan metadata, not tree/installation/
                # cleanup enrichment. Full inspection follows target resolution.
                if 'error' not in self.evidence.inspect(row['path']):return candidate
            if self.index:
                for row in self.index.exact_names(candidate,self.evidence.result.volume.drive):
                    if self.scan_changes and self.scan_changes.is_removed(row['path']):continue
                    if 'error' not in self.evidence.inspect(row['path']):return candidate
        return None

    def hierarchy_brief(self,item):
        """Compact display of verified hierarchy, retaining full evidence rows."""
        path=item['path'];rows=[]
        lines=[f"**Contents of `{path}` — retained scan**"]
        if item['kind']=='file':
            lines.append(f"File size: {item.get('logical_display','unavailable')}. Parent: `{ntpath.dirname(path)}`.")
            if item.get('is_reparse_point'):
                # A retained attribute can disagree with the live file. This is
                # display only; do not weaken protection or follow a link.
                try:
                    live_attributes = os.lstat(path).st_file_attributes
                except (OSError, AttributeError):
                    lines.append('The scan flagged a possible reparse point. Live attributes could not be checked.')
                else:
                    if live_attributes & 0x400:
                        lines.append('Windows marks this entry as a reparse point. The scan did not follow its target.')
                    else:
                        lines.append('The scan flagged a possible reparse point, but current Windows attributes do not show one.')
        else:
            direct=item.get('direct_contents',{})
            files, folders = direct.get('direct_files', 0), direct.get('direct_folders', 0)
            lines.append(f"Direct contents: {files:,} {'file' if files == 1 else 'files'} "
                         f"and {folders:,} {'folder' if folders == 1 else 'folders'}.")
            nested=0
            for number,row in enumerate(item.get('largest_direct_children',[])[:6]):
                rows.append(row)
                children = []
                child_label = 'child examples'
                if row.get('kind')=='folder' and not row.get('is_reparse_point') and nested<2:
                    page = self.call('list_children', {'path': row['path'], 'limit': 6})
                    children = page.get('items', [])
                    rows.extend(children)
                    nested += 1
                    if children and len(children) == page.get('total_children'):
                        child_label = 'contains'
                if number<3:
                    line=f"- `{ntpath.basename(row['path'])}` ({row.get('kind','item')}, {row.get('allocated_display','size unavailable')})"
                    if children:
                        names = ', '.join(f"`{ntpath.basename(child['path'])}`" for child in children)
                        line += f"; {child_label}: {names}"
                    lines.append(line)
            if len(item.get('largest_direct_children',[]))>3:lines.append('Largest three direct items shown; child names are examples.')
        return {'text':'\n'.join(lines),'items':rows}

    def resolve_subject(self, query, limit=8, *, scope=None, suggest=True, folders_only=False):
        """Resolve a name across the retained scan or within an explicit folder."""
        if not self.evidence:
            return {'items': [], 'partial': False}
        if ntpath.isabs(query):
            item = self.call('inspect_path', {'path': query})
            return {'items': [] if 'error' in item or (folders_only and item.get('kind') not in {'folder','drive'}) else [item], 'partial': False}
        matches = self.evidence.resolve_name(query, scope, limit=None,folders_only=folders_only)
        match_type='exact'
        if not matches:
            matches=self.evidence.related_names(query,scope,normalized=True,folders_only=folders_only)
            match_type='normalized'
        changes = self.scan_changes
        if changes and changes.stale:
            matches = [item for item in matches if not changes.is_removed(item['path'])]
        partial=limit is not None and len(matches)>limit
        candidates=[]
        if not matches and suggest:
            candidates=self.evidence.related_names(query,scope,folders_only=folders_only)
            if changes and changes.stale:
                candidates=[item for item in candidates if not changes.is_removed(item['path'])]
        return {'items':matches[:limit],'partial':partial,'match_type':match_type,
                'candidates':candidates[:8],'candidates_partial':len(candidates)>8}

    def _optional_applications(self,scope,limit, *, applications=None, include_protected=False):
        """Advice only: never add app folders to the existing deletion allowlist."""
        apps=[];seen=set()
        windows=os.environ.get('SystemRoot') or (os.environ.get('SystemDrive', 'C:') + r'\Windows')
        inventory = applications if applications is not None else (
            self.evidence._installed_applications(full=True) if limit is None
            else self.evidence._installed_applications())
        # ponytail: stop optional inventory matching after 40 ms. This is a
        # partial review list, not an exhaustive application/dependency audit.
        service_images, services_complete = registered_service_images() if inventory else ([], True)
        deadline = float('inf') if limit is None else time.monotonic() + .04
        managed = [app['location'] for app in inventory if app.get('location_verified')
                   and any(app.get(flag) for flag in ('no_remove', 'system_component', 'child_or_update'))] if limit is None else []
        install_roots = Counter(ntpath.normcase(ntpath.normpath(app['location'])) for app in inventory
                                if app.get('location_verified') and app.get('location'))
        personal = personal_folders() if inventory else ()
        for app in inventory:
            if time.monotonic() >= deadline:
                break
            path=app['location'];key=ntpath.normcase(path)
            if personal_storage_path(path, personal):
                continue
            protected_name = (driver_related(path, app['name'], app.get('description'), vendor_hints=False)
                              or ('installer2' in ntpath.normcase(path).split('\\') and driver_related(path))
                              or shared_component(path, app['name']))
            if protected_name and not include_protected:
                continue
            if limit is None and app.get('location_verified') and self.evidence.within(scope, path) and not self.evidence.within(path, scope):
                if not self.scan_changes or not self.scan_changes.affected(path):
                    apps.append({'name': app['name'], 'path': path, 'action': 'inside_installation'})
                continue
            if key in seen or install_roots[ntpath.normcase(ntpath.normpath(path))] > 1 or not self.evidence.within(path,scope):continue
            if not app.get('location_verified') or not app.get('uninstall_available') or not app.get('uninstall_string') or any(app.get(flag) for flag in ('system_component','no_remove','child_or_update')):continue
            if any(self.evidence.within(path, root) or self.evidence.within(root, path) for root in managed):continue
            if windows and self.evidence.within(path,windows):continue
            if self._removal_assessment(path)['category'] in {'system_managed', 'container_review_children'}:continue
            item=self.evidence.inspect(path)
            if 'error' in item or item['kind']!='folder' or item.get('is_reparse_point'):continue
            if self.scan_changes and self.scan_changes.affected(item['path']):continue
            current=item['frn'];ancestors=set();protected=False
            while current != self.evidence.result.root_frn and current not in ancestors and current in self.evidence.result.records:
                ancestors.add(current);record=self.evidence.result.records[current]
                if record.attributes & 0x400:protected=True;break  # System attribute alone does not establish an OS dependency.
                if current==self.evidence.result.root_frn:break
                current=record.parent_frn
            if protected or current != self.evidence.result.root_frn:continue
            # A shared install root is not one application's removable directory.
            if any(ntpath.normcase(path)==ntpath.normcase(os.environ.get(key,'')) for key in
                   ('ProgramFiles','ProgramFiles(x86)','ProgramData','USERPROFILE','APPDATA','LOCALAPPDATA')):continue
            seen.add(key)
            services = sorted({name for image, name in service_images if self.evidence.within(image, path)})
            if services:
                apps.append({'name': app['name'], 'path': item['path'], 'services': services,
                             'action': 'review_dependency', 'space': item.get('allocated_display')})
                continue
            if protected_name or contains_driver_files(self.evidence.result, item['frn'], vendor_hints=False):
                if include_protected:
                    apps.append({'name': app['name'], 'path': item['path'], 'space': item.get('allocated_display'),
                                 'action': 'review_dependency',
                                 'protection_reason': 'Driver files or shared components may be needed by your hardware or apps.'})
                continue
            # Preserve the stricter action eligibility for vendor areas. The
            # inventory can still explain the supported uninstall route.
            if not driver_related(path, app['name'], app.get('description'), app.get('display_icon')) and not contains_driver_files(self.evidence.result, item['frn']):
                self._uninstall_actions[key]=CleanupSuggestion(path=item['path'],title=app['name'],
                    reason='Optional application uninstall. Review dependencies and preserve needed data first.',
                    allocated=item.get('allocated_bytes') or 0,contents_only=False,action='uninstall:'+app['uninstall_string'])
            records = self.evidence.result.records
            observed_files = [records[frn].name for frn in self.evidence.result.children.get(item['frn'], ())
                              if frn in records and records[frn].name.casefold().endswith('.exe')][:2]
            apps.append({'name':app['name'],'path':item['path'],'publisher':app.get('publisher',''),
                         'description':app.get('description',''), 'observed_files':observed_files,
                         'space':item.get('allocated_display'), 'allocated':item.get('allocated_bytes'),
                         'services_complete':services_complete, 'action':'review_for_uninstall','method':'Windows Installed apps or the application uninstaller',
                         'conditions':'Only if you no longer need the application. Check dependent work and preserve needed data first.',
                         'limits':'Registration does not verify current use, dependencies or safety. Do not delete its folder directly.'})
        apps.sort(key=lambda app: (app.get('allocated') is None, -(app.get('allocated') or 0), app['path'].casefold()))
        return apps[:limit]

    def _record_fact(self,path,field,value,answer,**metadata):
        index=self.analytics_index or self.index
        if index:
            try:return index.record_fact(path,field,value,answer,**metadata)
            except (OSError,sqlite3.Error) as exc:
                return {'path':path,'field':field,'value':value,'answer':answer,**metadata,'persistence_error':str(exc)}
        return {'path':path,'field':field,'value':value,'answer':answer}

    def _windows_assessment(self,entry):
        """Enrich existing evidence, without overriding benchmark's risk or policy."""
        system_drive=os.environ.get('SystemDrive','C:').rstrip('\\')
        if ntpath.splitdrive(entry['path'])[0].casefold()!=system_drive.casefold():return None
        # Windows supplies these paths. Longest match distinguishes user app data
        # from personal files; drive location alone is not a deletion verdict.
        locations=[(os.environ.get(key),role,method) for key,role,method in (
            ('SystemRoot','Windows-managed area','Windows servicing or Storage cleanup'),
            ('ProgramFiles','Installed-application area','Application uninstaller or Installed apps'),
            ('ProgramFiles(x86)','Installed-application area','Application uninstaller or Installed apps'),
            ('ProgramData','Shared application data','Owning application settings; assess specific contents'),
            ('USERPROFILE','User-profile area','Review the actual personal or application contents'),
            ('APPDATA','User application data','Owning application settings; preserve needed state'),
            ('LOCALAPPDATA','User application data','Owning application settings; preserve needed state'))]
        matches=[row for row in locations if row[0] and self.evidence.within(entry['path'],row[0])]
        match=max(matches,key=lambda row:len(row[0])) if matches else None
        known=entry.get('known_location') or {}
        policy = self._removal_assessment(entry['path'])
        # ponytail: reuse the existing bounded direct-child sample; page the tree
        # for a complete review instead of scanning the drive on every question.
        children = entry.get('largest_direct_children', [])[:6]
        return {'role':match[1] if match else 'Specific role not verified',
                'removal_assessment':policy,
                'child_reviews':[{'path':child['path'], 'category':self._removal_assessment(child['path'])['category']}
                                 for child in children if child.get('path')],
                'review_coverage':'At most six observed direct children; not an exhaustive cleanup or dependency audit.',
                'basis':'Current Windows environment location' if match else 'No native-location match; inspect supplied contents and purpose clues',
                'native_location':match[0] if match else None,
                'supported_method':known.get('advice') or (match[2] if match else 'Establish the item role before a change recommendation'),
                'registered_applications':entry.get('purpose_evidence',{}).get('installation_matches',[]),
                'limits':'Location is not proof of active use, dependency, permissions or deletion safety. Application files are not automatically OS components.',
                'documentation':'https://support.microsoft.com/en-us/windows/experience/storage-filemanagement/free-up-drive-space-in-windows'}

    @staticmethod
    def _removal_assessment(path):
        """Compare scanned paths with the existing sensitive-location reference."""
        reference = path
        for key, role_root in (('SystemRoot', 'Windows'), ('ProgramFiles', 'Program Files'),
                               ('ProgramFiles(x86)', 'Program Files (x86)'), ('ProgramData', 'ProgramData')):
            native = os.environ.get(key)
            if native and ScanEvidence.within(path, native):
                relative = ntpath.relpath(path, native)
                reference = ntpath.join(ntpath.splitdrive(path)[0] + '\\', role_root,
                                        relative if relative != '.' else '')
                break
        guard = assess_path(reference)
        parts = [part for part in ntpath.normpath(reference).casefold().split('\\')[1:] if part]
        first = parts[0] if parts else ''
        critical = (first.startswith('$') and guard['risk'] == 'protected') or first in {'boot', 'recovery', 'system volume information',
                    'pagefile.sys', 'swapfile.sys', 'hiberfil.sys'}
        if first == 'windows' and (guard['risk'] == 'protected' or
                                  len(parts) > 1 and parts[1] in {'system32', 'syswow64', 'winsxs', 'servicing'}):
            critical = True
        container = not parts or (len(parts) == 1 and first in {'users', 'program files', 'program files (x86)', 'programdata'})
        container = container or (first == 'users' and len(parts) == 2) or driver_suite_container(parts)
        app_area = first in {'program files', 'program files (x86)'} or parts[2:5] == ['appdata', 'local', 'programs']
        if critical:
            category = 'system_managed'
        elif container:
            category = 'container_review_children'
        elif app_area:
            category = 'application_removal_review'
        elif guard['risk'] == 'managed_cleanup':
            category = 'managed_cleanup_review'
        elif guard['risk'] == 'review':
            category = 'personal_data_review'
        else:
            category = 'unverified'
        return {'category':category, 'basis':'Known path role; not a permission or dependency check',
                'sensitive_reference_match':critical or container,
                'os_dependency':'Known system role' if critical else 'Not established by location or scan attributes',
                'direct_action_guidance':guard['guidance'],
                'limits':'Unlisted does not mean disposable. Application removal is distinct from deleting its installation files.'}

    def _indexed_item(self,row):
        # Recheck database hits against the active scan, not a previous scan's paths.
        entry=self.evidence.inspect(row['path']) if self.evidence else {'error':'No scan'}
        if 'error' in entry: return {}
        entry['modified_time']=row.get('modified_time') or None
        value=entry['modified_time']
        entry['modified_date']=datetime.fromtimestamp(value,timezone.utc).date().isoformat() if value else 'unknown'
        return entry
