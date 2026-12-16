import {test} from 'node:test';
import assert from 'node:assert/strict';
import {registeredToolNames} from '../app/dsh_host_tools.mjs';
import {assertModelingInventory,toolDenial} from '../app/dsh_tool_policy.mjs';

test('SDK plugin growth does not grant additional tools or native writers', () => {
  const host=new Set(['sketchup_apply_parts']);
  for (const name of ['document_render','schedule_create','cordis_inspect','team_task_list','unreviewed']) {
    assert.throws(()=>assertModelingInventory([...host,name],host,true));
    assert.ok(toolDenial({name,agent:{id:1}},{hostNames:host,rootAgentId:1}));
  }
  assert.throws(()=>assertModelingInventory(['skill'],host,true));
  assert.throws(()=>assertModelingInventory([...host,'skill'],host,false));
  assertModelingInventory([...host,'skill','subagent','wait_agent'],host,true);
  assert.ok(toolDenial({name:'sketchup_apply_parts',agent:{id:2}},{hostNames:host,rootAgentId:1}));
});

test('inspect the registry actually exposed by each SDK generation', () => {
  for (const api of ['schemas', 'getAll']) {
    assert.deepEqual(registeredToolNames({[api]: () => [{name:'read'}, {name:'unexpected'}]}), ['read','unexpected']);
    for (const bad of [undefined, {}, [null], [{name:' '}], [{name:'read'},{name:'read'}]]) {
      assert.throws(() => registeredToolNames({[api]: () => bad}));
    }
  }
  assert.throws(() => registeredToolNames({}));
});
