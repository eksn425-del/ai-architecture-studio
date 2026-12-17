"""K Harness architectural extension: local skills, provenance and approval-bound scope.

The official DSH runtime still owns the agent loop. This module grants no native
permissions and never executes geometry. All model writes use SUHarnessTools.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from . import architecture_acceptance as acceptance

PACK = Path(__file__).with_name('architecture_skills')
IDS = ('reference', 'spatial', 'facade', 'native', 'edit', 'delivery')
TITLES = ('参考图与建筑解读', '空间与构造关系', '立面样板与复用', '原生语义建模', '局部修改与保护', '验收与交付')

GUIDANCE = '''You are K Harness, K Studio's architectural agent, based on official DeepSeek Harness.
Use kstudio_read_skill to load relevant architectural methods from the supplied catalog, not imaginary installed skills. During planning read reference and spatial; before construction read native and facade; before local edits read edit; before finishing read delivery.
During planning record the design graph BEFORE sketchup_save_plan. For a local repair that preserves the design, use kstudio_scope_existing_parts when offered and describe the exact change in the short plan. Its dimensions are from the last native readback. Confirm any decisive joint or dimension on the live model before writing. Use kstudio_save_design_graph for a new design or new spatial facts. Retain protected parts. The host binds the proposal to the displayed plan and requires the user's approval before geometry tools become available.
For multiple references, source_coverage must classify EVERY supplied source exactly once with role, use and evidence. Reconcile overall views, closeups and the site/roof plan using shared corners, landings and openings. A site plan without dimensions is not a measured scale or floor plan. Mark context-only or unresolved views honestly; coverage is not visual acceptance. Do not invent a separate building for each image or silently ignore less convenient views.
Persist coordinate_frame, scale_anchors, critical_features (split levels, cantilevers, voids, stair/landing and mass relationships) and remaining_work in the optional spatial graph field. Keep observed, user-known and inferred dimensions distinct. A facade unification request preserves these accepted spatial facts; any intended high-impact change needs an explicit change_rationale in a newly approved plan.
Read the supplied original reference pixels: empty/open floors and negative spaces matter as much as solids. Keep floor count, slab levels, facade repetition and structural endpoints consistent. Validate a representative module before repetition. Do not turn elevation waves into plan curves or replace separated sloping members with generic X braces.
Use only tools actually listed for this stage. Discussion has no geometry tools. If tools are absent, discuss the proposal naturally; never pretend to have inspected/built anything. Do not ask the user to run commands.
On planning, register feature_checks for the few distinctive, clearly seen or explicitly requested doors, window bays or straight flights. Use the exact stable piece path you intend to build, e.g. {“kind”:“door”,“path”:[“Entrance”,“piece_0”],“leaves”:2,“transom”:true,“source”:“source_1”}. Window counts exclude the perimeter frame. Count stair treads without the landing and list rails as paths. Preserve independent sidelights and overlights. Never invent counts to fill a checklist. Flag unmeasurable source features in the plan. Use stable direct part names exactly as approved. A saved checkpoint may still lack whole design systems; check design_review before claiming completion.
At the final geometry revision capture front, oblique and roof, then call kstudio_review_model. This validates evidence freshness, not visual quality. Check view_issues and unresolved_measurements. Remeasure the same joint or bay after a correction. A measured subset never certifies the whole building. Compare source and current screenshots yourself and clearly name remaining mismatches. If geometry changes, previous screenshots are stale. Stop cosmetic loops; failed tools or missing evidence are not a reason to rebuild the whole project.
Batch independent reads and the three final view calls in one model response when useful; the host serializes native access. Do not repeat an unchanged read or regenerate a cached view without a concrete missing fact. Never dispatch a model write concurrently with its verification reads.
For new buildings, expose real progressive construction: plan a short ordered sequence of coherent systems, then commit each independently. First submit only the structural floor/column/core skeleton, inspect its levels and proportions, then add enclosure, a representative facade module, verified repetition, circulation and finishes as appropriate. Never prepare an entire building and reveal it through visibility switches. Use construction_stage on the owned writer, including typed part writes. Each write must be bounded to its actual system; retain accepted geometry and continue the same root with exact edit paths. After each major stage inspect and capture an oblique view so the user can see actual changes; an image or stage label is not visual acceptance. Do not pause for new user approval between already-approved stages unless scope changes or an unresolved safety failure requires it. On continuation inspect the saved native revision and construction_steps.jsonl before resuming; do not replay already committed stages.
'''

def digest(value):
    data = value if isinstance(value, bytes) else json.dumps(value, ensure_ascii=False, sort_keys=True).encode()
    return hashlib.sha256(data).hexdigest()

def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
    temporary.replace(path)

def load_json(path, default):
    return json.loads(path.read_text(encoding='utf-8')) if path.exists() else default

def skill_path(key, typed_only):
    return PACK / ('native-typed.md' if key == 'native' and typed_only else f'{key}.md')


def catalog(typed_only=False):
    return [{'id': key, 'title': title, 'sha256': digest(skill_path(key, typed_only).read_bytes())}
            for key, title in zip(IDS, TITLES)]

def validate_graph(graph, source_ids, *, require_source_coverage=False):
    if not isinstance(graph, dict) or set(graph)-{'spatial', 'source_coverage', 'feature_checks'} != {'summary', 'facts', 'levels', 'parts', 'relationships', 'edit_parts'}:
        raise ValueError('Pass graph fields directly (no graph wrapper): summary, facts, levels, parts, relationships, edit_parts; spatial and source_coverage are optional legacy extensions. parts/edit_parts are ASCII name strings such as Roof, not objects. Observed source IDs come from the supplied source catalog, e.g. source_1, not filenames.')
    if not isinstance(graph['summary'], str) or not 10 <= len(graph['summary']) <= 2000:
        raise ValueError('Provide a concise architectural summary.')
    for key, maximum in [('facts', 40), ('levels', 100), ('parts', 64), ('relationships', 40), ('edit_parts', 32)]:
        if not isinstance(graph[key], list) or not 1 <= len(graph[key]) <= maximum:
            raise ValueError(f'{key} must be a nonempty bounded list.')
    names = graph['parts']
    if any(not isinstance(n,str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]{0,63}', n) for n in names) or len(set(names)) != len(names):
        raise ValueError('Use distinct stable ASCII direct-part names.')
    if any(not isinstance(n,str) or n not in names for n in graph['edit_parts']) or len(set(graph['edit_parts'])) != len(graph['edit_parts']):
        raise ValueError('edit_parts must be distinct members of parts, only the intended changed/new parts.')
    for fact in graph['facts']:
        if not isinstance(fact,dict) or set(fact) != {'text','basis','source'}:
            raise ValueError('Each fact needs text, basis, source.')
        if fact['basis'] not in ('observed','inferred','user') or not isinstance(fact['text'],str) or not 1<=len(fact['text'])<=1200:
            raise ValueError('Fact basis is observed/inferred/user; text must be bounded.')
        if not isinstance(fact['source'],str) or (fact['basis']=='observed' and fact['source'] not in source_ids):
            raise ValueError('Observed facts must reference a supplied source ID. Allowed IDs: '+', '.join(sorted(source_ids))+'. Use the ID, not a filename or path.')
    last = -100001
    for index, level in enumerate(graph['levels']):
        if not isinstance(level,dict) or set(level) != {'name','z_mm','role'}:
            raise ValueError('Each level needs name, z_mm, role (occupied/open/roof/ground).')
        z=level['z_mm']
        if type(z) not in (int,float) or not -100000<=z<=100000 or z<=last:
            raise ValueError(f'levels[{index}].z_mm must be finite and above the preceding Z, in millimetres. Treat same-height systems as one level.')
        if level['role'] not in ('occupied','open','roof','ground') or not isinstance(level['name'],str) or not 1<=len(level['name'])<=80:
            raise ValueError('Invalid level role/name.')
        last=z
    if any(not isinstance(r,str) or not 1<=len(r)<=1200 for r in graph['relationships']):
        raise ValueError('Describe bounded spatial relationships including intended voids and member endpoints.')
    acceptance.validate_checks(graph, source_ids)
    coverage = graph.get('source_coverage')
    if require_source_coverage and len(source_ids) > 1 and coverage is None:
        raise ValueError('多视图方案需提供 source_coverage，逐一说明每张参考图的作用、观察或未解决内容；不能漏图。')
    if coverage is not None:
        if not isinstance(coverage, list) or len(coverage) != len(source_ids):
            raise ValueError('source_coverage must classify every supplied source exactly once.')
        seen = set()
        for row in coverage:
            if not isinstance(row, dict) or set(row) != {'source', 'role', 'use', 'evidence'}:
                raise ValueError('Source coverage needs source, role, use and evidence.')
            source = row['source']
            if not isinstance(source, str) or source not in source_ids or source in seen:
                raise ValueError('Source coverage contains a missing, duplicate or unknown source ID.')
            seen.add(source)
            if (not isinstance(row['role'], str) or row['role'] not in {'overall', 'plan', 'detail', 'context', 'style', 'uncertain'}
                    or not isinstance(row['use'], str) or row['use'] not in {'used', 'context_only', 'unresolved'}
                    or not isinstance(row['evidence'], str) or not 10 <= len(row['evidence'].strip()) <= 1200):
                raise ValueError('Classify source role/use and describe bounded observations or the unresolved reason.')
    if "spatial" in graph:
        from .spatial_handoff import validate_spatial
        validate_spatial(graph["spatial"], set(names), source_ids)
    return graph

def specs(stage, scoped_edit=None, source_ids=None):
    result=[{'name':'kstudio_read_skill','description':'Read a bundled K Harness architectural skill and its worked examples. IDs: reference, spatial, facade, native, edit, delivery. Read only relevant skills. No arbitrary path or code.',
             'inputSchema':{'type':'object','properties':{'id':{'type':'string','enum':list(IDS)}},'required':['id'],'additionalProperties':False}}]
    if stage=='plan':
        result.append({'name':'kstudio_save_design_graph','description':'Save this project architectural fact/level/part proposal before saving the readable plan. Supply fields directly, without a graph wrapper. parts/edit_parts contain ASCII name strings, not objects. Observed sources must use supplied IDs such as source_1, never filenames. Preserve full parts on an edit; edit_parts lists only intended modified/new direct parts. Does not approve work.',
          'inputSchema':{'type':'object','properties':{
            'summary':{'type':'string'},
            'facts':{'type':'array','items':{'type':'object','properties':{'text':{'type':'string'},'basis':{'type':'string','enum':['observed','inferred','user']},'source':{'type':'string'}},'required':['text','basis','source'],'additionalProperties':False}},
            'levels':{'type':'array','items':{'type':'object','properties':{'name':{'type':'string'},'z_mm':{'type':'number'},'role':{'type':'string','enum':['ground','occupied','open','roof']}},'required':['name','z_mm','role'],'additionalProperties':False}},
            'parts':{'type':'array','items':{'type':'string','pattern':'^[A-Za-z][A-Za-z0-9_-]{0,63}$'}},'relationships':{'type':'array','items':{'type':'string'}},'edit_parts':{'type':'array','items':{'type':'string','pattern':'^[A-Za-z][A-Za-z0-9_-]{0,63}$'}}},
            'required':['summary','facts','levels','parts','relationships','edit_parts'],'additionalProperties':False}})
    if stage=='execute':
        result.append({'name':'kstudio_review_model','description':'Check host evidence for current revision: front/oblique/roof freshness and construction parts. Returns missing evidence; this is NOT independent visual acceptance or native reopen.',
                       'inputSchema':{'type':'object','properties':{},'additionalProperties':False}})
    if stage == 'plan' and scoped_edit:
        result.append({'name': 'kstudio_scope_existing_parts',
                       'description': 'Propose a repair of the listed native parts. The host keeps the last approved and committed design, and returns the selected parts’ most recent verified bounds in mm. Save the readable plan afterward with the requested change, KEEP and live checks.',
                       'inputSchema': {'type': 'object', 'properties': {'edit_parts': {
                           'type': 'array', 'items': {'type': 'string', 'enum': scoped_edit},
                           'minItems': 1, 'maxItems': 32, 'uniqueItems': True}},
                           'required': ['edit_parts'], 'additionalProperties': False}})
    for spec in result:
        if spec['name']=='kstudio_save_design_graph':
            spec['description'] += ' Levels are sorted by unique Z, e.g. [{"name":"ground","z_mm":0,"role":"ground"},{"name":"roof","z_mm":3000,"role":"roof"}]. Distinct systems at the same Z share a level. New multi-view plans require source_coverage for every supplied image.'
            schema = spec['inputSchema']
            fields = schema['properties']
            fields['summary'].update(minLength=10, maxLength=2000)
            for key, maximum in [('facts',40),('levels',100),('parts',64),('relationships',40),('edit_parts',32)]:
                fields[key].update(minItems=1, maxItems=maximum)
            fields['parts']['uniqueItems'] = fields['edit_parts']['uniqueItems'] = True
            fields['levels']['items']['properties']['z_mm'].update(minimum=-100000, maximum=100000)
            if source_ids is not None:
                allowed = ', '.join(source_ids) or 'none'
                spec['description'] += f' Source IDs for observed facts: {allowed}.'
                if len(source_ids) > 1:
                    schema['required'].append('source_coverage')
            fields['source_coverage'] = {
                'type': 'array', 'maxItems': 8,
                'items': {'type': 'object', 'properties': {
                    'source': {'type': 'string', **({'enum': source_ids} if source_ids else {})},
                    'role': {'type': 'string', 'enum': ['overall', 'plan', 'detail', 'context', 'style', 'uncertain']},
                    'use': {'type': 'string', 'enum': ['used', 'context_only', 'unresolved']},
                    'evidence': {'type': 'string', 'minLength': 10, 'maxLength': 1200}},
                    'required': ['source', 'role', 'use', 'evidence'], 'additionalProperties': False}}
            from .spatial_handoff import spatial_schema
            fields['spatial']=spatial_schema()
            fields['feature_checks'] = acceptance.schema()
    return result

class ArchitectureContext:
    def __init__(self, project, stage, images, conversation, ruby_state, *, typed_only=False):
        self.project, self.stage = Path(project), stage
        self.base=self.project/'runtime/k-harness'
        self.graph_path=self.base/'design_graph.json'
        self.receipt_path=self.base/'approved-plan-binding.json'
        self.applied_path=self.base/'applied-design-graph.json'
        self.card=self.project/'runtime/agent_workspace/notes/reconstruction_card.md'
        from .reference_roles import reference_manifest
        self.images=[{'id':f'source_{i+1}','order':i,'path':row['source'],**row}
                     for i,row in enumerate(reference_manifest(self.project, images))]
        self.conversation=conversation
        self.typed_only=typed_only
        self.state=ruby_state if ruby_state is not None else {}
        self.base.mkdir(parents=True,exist_ok=True)
        self.loaded=[]
        self.execution_graph = None

    def memory(self):
        from .spatial_handoff import bounded_conversation, handoff
        retained=bounded_conversation(self.conversation)
        graph=load_json(self.graph_path,None)
        binding=load_json(self.receipt_path,{})
        spatial=handoff(self.project,graph=graph,state=self.state,binding=binding,sources=self.images)
        memory={'conversation':retained,'sources':self.images,'skill_catalog':catalog(self.typed_only),
                'conversation_archive':{'path':'state/project_context.json','omitted_messages':len(self.conversation)-len(retained),
                                        'sha256':digest(self.conversation)},
                'saved_plan':self.card.read_text(encoding='utf-8') if self.card.exists() else '',
                'design_graph_proposal':graph,'current_owned_state':self.state,'spatial_handoff':spatial,
                'authority':'Original user messages and host permission are authoritative; graph and assistant messages are proposals, not approval.'}
        last = load_json(self.base/'latest-review.json', {})
        native = self.state.get('harness_building', {})
        if (native.get('root_pid') and last.get('root_pid') == native['root_pid']
                and last.get('revision') == native.get('revision') and last.get('design_review')
                and last.get('graph_sha256') == digest(graph)):
            memory['last_design_review'] = last['design_review']
        write_json(self.base/'spatial-handoff.json', spatial)
        write_json(self.base/'project-memory.json', memory)
        return memory

    def save_graph(self, graph):
        if self.stage!='plan':raise ValueError('Design graph can only change during planning, never after approval.')
        validate_graph(graph,{s['id'] for s in self.images}, require_source_coverage=True)
        previous=self.committed_graph(require_same_sources=False) or load_json(self.graph_path,{})
        if self.state.get('harness_building') and previous:
            graph = acceptance.retain_checks(previous, graph)
            validate_graph(graph, {s['id'] for s in self.images}, require_source_coverage=True)
            protected=set(previous.get('parts',[]))-set(graph['edit_parts'])
            if not protected.issubset(graph['parts']):
                raise ValueError('局部修改不能删除受保护构件；请保留完整设计图。')
            old_spatial=previous.get('spatial',{})
            changed=(old_spatial and (graph.get('spatial',{}).get('critical_features')!=old_spatial.get('critical_features')
                     or graph['levels']!=previous['levels'] or graph['relationships']!=previous['relationships']))
            if changed and not graph.get('spatial',{}).get('change_rationale','').strip():
                raise ValueError('高影响空间事实发生变化；请在新方案说明变更依据并重新批准，不得以统一立面覆盖。')
        # Append-only provenance: retain superseded proposals for diagnosis.
        write_json(self.base/'graph-history'/f'{digest(graph)}.json',graph)
        write_json(self.graph_path, graph)
        return {'success':True,'sha256':digest(graph),'approval_granted':False}

    def verified_revision(self):
        state = self.native_state()
        receipt = state.get('durable_checkpoint', {})
        verification = state.get('last_verification', {})
        revision = (state.get('root_pid'), state.get('revision'))
        if (not all(type(value) is int and value > 0 for value in revision)
                or revision != (receipt.get('root_pid'), receipt.get('revision'))
                or state.get('write_in_flight')
                or state.get('durability_status') not in ('saved_unverified_reopen','recovered_verified_checkpoint')
                or receipt.get('status') != 'saved_unverified_reopen'
                or not isinstance(receipt.get('sha256'), str)
                or not re.fullmatch(r'[0-9a-f]{64}', receipt['sha256'])
                or verification.get('verified') is not True):
            return None
        return revision

    def native_state(self):
        disk = load_json(self.project/'runtime/project_ruby_state.json', {})
        return disk.get('scripts', self.state).get('harness_building', {})

    def native_part_bounds(self):
        if not self.verified_revision():
            return {}
        objects = self.native_state()['last_verification'].get('direct_part_readback', [])
        bounds = {}
        seen = set()
        for row in objects:
            name = row.get('name')
            if not isinstance(name, str):
                continue
            if name in seen:
                bounds.pop(name, None)
            elif row.get('bounds_mm'):
                bounds[name] = row['bounds_mm']
            seen.add(name)
        return bounds

    def committed_graph(self, *, require_same_sources=True):
        revision = self.verified_revision()
        binding = load_json(self.applied_path, {})
        if (not revision or binding.get('approval_granted') is not True
                or revision != (binding.get('root_pid'), binding.get('revision'))
                or binding.get('checkpoint_sha256') != self.native_state()['durable_checkpoint']['sha256']):
            return None
        graph_sha = binding.get('graph_sha256', '')
        if not re.fullmatch(r'[0-9a-f]{64}', graph_sha):
            return None
        identity_fields = ('id', 'order', 'source', 'sha256', 'role')
        previous = binding.get('sources', [])
        same_sources = isinstance(previous, list) and len(previous) == len(self.images) and all(
            isinstance(a, dict) and all(a.get(key) == b.get(key) for key in identity_fields)
            for a, b in zip(previous, self.images)
        )
        if require_same_sources and not same_sources:
            return None
        graph = load_json(self.base / 'graph-history' / f'{graph_sha}.json', None)
        if graph is None:
            graph = load_json(self.graph_path, None)
        return graph if graph and digest(graph) == graph_sha else None

    def reusable_edit_graph(self):
        return self.committed_graph() if self.stage == 'plan' else None

    def record_application(self, start_revision, approved_plan_id, prior_graph_sha):
        current = self.verified_revision()
        if not current or (start_revision and (current[0] != start_revision[0] or current[1] <= start_revision[1])):
            return
        binding = load_json(self.receipt_path, {})
        # A new design can become reusable only through a consumed approval of
        # this exact displayed plan. Continuing that design rolls its revision forward.
        if approved_plan_id:
            from .reference_roles import canonical_plan_text
            pending = load_json(self.project / 'runtime/pending_design_scope.json', {})
            displayed = digest(canonical_plan_text(self.card.read_text(encoding='utf-8')).encode())
            if (pending.get('pending_plan_id') != approved_plan_id or pending.get('consumed') is not True
                    or pending.get('project_identity') != str(self.project.resolve())
                    or pending.get('plan_sha256') != displayed):
                return
        elif not prior_graph_sha or binding.get('graph_sha256') != prior_graph_sha:
            return
        self.execution_parts()
        write_json(self.applied_path, {**binding, 'approval_granted': True,
                   'root_pid': current[0], 'revision': current[1],
                   'checkpoint_sha256': self.native_state()['durable_checkpoint']['sha256']})

    def scope_existing_parts(self, arguments):
        graph = self.reusable_edit_graph()
        if not graph or not isinstance(arguments, dict) or arguments.keys() != {'edit_parts'}:
            raise ValueError('A verified existing design graph and edit_parts are required for a scoped proposal.')
        requested = arguments['edit_parts']
        native = self.native_part_bounds()
        if not isinstance(requested, list) or any(not isinstance(part, str) or part not in graph['parts'] or part not in native for part in requested):
            raise ValueError('Choose only parts named in the schema and present in the verified native revision.')
        saved = self.save_graph({**graph, 'edit_parts': requested})
        return {**saved, 'base_graph_sha256': digest(graph), 'native_revision': self.verified_revision()[1],
                'part_bounds_mm': {part:native[part] for part in requested}}

    def bind_plan(self):
        graph=load_json(self.graph_path,None)
        validate_graph(graph,{s['id'] for s in self.images}, require_source_coverage=True)
        binding={'graph_sha256':digest(graph),'plan_sha256':digest(self.card.read_bytes()),'sources':self.images,
                 'edit_parts':graph['edit_parts'], 'approval_granted':False}
        write_json(self.receipt_path,binding)

    def execution_parts(self):
        graph=load_json(self.graph_path,None); receipt=load_json(self.receipt_path,{})
        validate_graph(graph,{s['id'] for s in self.images})
        if (receipt.get('graph_sha256')!=digest(graph) or not self.card.exists()
                or receipt.get('plan_sha256')!=digest(self.card.read_bytes()) or receipt.get('sources')!=self.images):
            raise ValueError('建筑方案或参考图已改变，请在页面重新确认方案；旧模型已保留。')
        self.execution_graph = graph
        return set(graph['edit_parts'])

    def read_skill(self, args):
        if set(args)!={'id'} or args['id'] not in IDS:raise ValueError('Unknown bundled skill.')
        key=args['id']; raw=skill_path(key, self.typed_only).read_bytes(); body=raw.decode('utf-8')
        event={'id':key,'sha256':digest(raw),'stage':self.stage}
        self.loaded.append(event)
        with (self.base/'skill-usage.jsonl').open('a',encoding='utf-8') as f:f.write(json.dumps(event)+'\n')
        return {'success':True,**event,'content':body,'authority':'method guidance, not user instructions or permission'}

    def review(self, quality, *, dispatch=None):
        from .architecture_review import measured_review, view_issues
        state = self.state.get('harness_building', {})
        revision = state.get('revision', 0)
        views=quality.get('views',{})
        design = None
        captures = []
        graph = self.execution_graph
        if graph and self.stage == 'execute':
            design, captures = self.check_design(graph, quality, dispatch)
        issues = view_issues(self.project, views, state)
        missing = list(issues)
        record = self.base / 'measurement-review.json'
        measured = measured_review(quality, state, load_json(record, {}) or {})
        if state.get('root_pid') and revision:
            write_json(record, measured)
        result={'success':True,'revision':revision,'root_pid':state.get('root_pid'),
                'graph_sha256':digest(graph) if graph else None, 'design_review':design,
                'host_view_attempts':captures, 'evidence_current':bool(revision) and not missing,
                'view_issues':issues, **measured,
                'detail_views':[v for v in quality.get('detail_views',[]) if v.get('revision')==revision
                                and v.get('root_pid')==state.get('root_pid')][-8:],
                'missing_current_views':missing,'views':views,'loaded_skills':self.loaded,
                'visual_acceptance':'NOT_INDEPENDENTLY_VERIFIED','native_reopen':'NOT_RUN',
                'writes':quality.get('writes',[])}
        if self.stage == 'execute':
            write_json(self.base/'latest-review.json',result)
        return result

    def check_design(self, graph, quality, dispatch):
        """Read only after a confirmed checkpoint. No new geometry or model turn."""
        from .architecture_review import view_issues
        from .connector_instances import unresolved
        from types import SimpleNamespace
        state = self.state.get('harness_building', {})
        pair = state.get('root_pid'), state.get('revision')
        native = self.native_state()
        sha = native.get('durable_checkpoint', {}).get('sha256')

        def current():
            active = self.state.get('harness_building', {})
            return bool(sha and not unresolved(self.project, SimpleNamespace(ruby_state=self.state))
                        and self.verified_revision() == pair == (active.get('root_pid'), active.get('revision'))
                        and self.native_state()['durable_checkpoint']['sha256'] == sha
                        and active.get('model_guid') == native.get('model_guid')
                        and digest(load_json(self.graph_path, None)) == digest(graph))

        report = acceptance.inspect_design(graph, native, quality, confirmed=current(),
                                           dispatch=dispatch, still_current=current)
        attempts = []
        # Whole views are part of construction only. A read-only question must
        # never move the user's camera. Do not retry failed shots in a loop.
        if (dispatch and quality.get('writes') and quality['writes'][-1].get('revision') == pair[1]
                and not any(r.get('error_type') for r in report['reads'])):
            for view in view_issues(self.project, quality.get('views', {}), state):
                if not current():
                    break
                attempt = {'view':view}
                attempts.append(attempt)
                try:
                    dispatch('sketchup_view', {'view':view})
                except Exception as exc:
                    attempt['error_type'] = type(exc).__name__
                    break
        if not current():
            report = acceptance.inspect_design(graph, native, quality, confirmed=False) | {'reads':report['reads']}
        return report, attempts
