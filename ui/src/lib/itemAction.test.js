import {afterEach,describe,it,expect} from 'vitest';
import {render} from 'svelte/server';
import ItemAction from '../ItemAction.svelte';
import {setLocale} from './i18n.js';
import {itemAction} from './itemAction.js';

afterEach(() => setLocale('en'));

describe('factual next action',()=>{
  it('prioritizes directed human questions above blockers and queue assignment',()=>{
    expect(itemAction({has_open_question:true,assignee:'queue',work_signals:{question_for_viewer:true,blocked_by:['DEMO-2']}},{virtualHandles:new Set(['queue'])}).key).toBe('action.yourAnswer');
    expect(itemAction({has_open_question:true,work_signals:{question_for_viewer:false}}).key).toBe('action.answer');
  });
  it('uses only active blocker signals and real execution state',()=>{
    expect(itemAction({relations:{blocked_by:['DEMO-2']},work_signals:{blocked_by:[]}})).toBeNull();
    expect(itemAction({work_signals:{blocked_by:['DEMO-3']}}).params.refs).toBe('DEMO-3');
    expect(itemAction({last_delivery_at:'now'})).toBeNull();
    expect(itemAction({work_signals:{execution:{status:'running'}}}).key).toBe('action.running');
  });
  it('shows a pending human test even when the ticket status is completed',()=>{
    expect(itemAction({
      human_test_pending: true, human_test_by: 'person', work_signals: {closed: true},
    })).toMatchObject({key: 'ticket.humanTestWaiting', responsible: 'person'});
  });
  it('preserves blocker owner/condition and recognizes only known virtual queues',()=>{
    const execution={status:'blocked',reason:'Missing capability',responsible:'person',resume_condition:'Configure access'};
    expect(itemAction({execution})).toMatchObject({key:'action.blocked',reason:execution.reason,responsible:'person',condition:'Configure access'});
    expect(itemAction({assignee:'queue'},{virtualHandles:new Set(['queue'])}).key).toBe('action.queue');
    expect(itemAction({assignee:'agent'})).toBeNull();
  });
  it('shows the agent who started manual work on a shared assignment',()=>{
    const item = {assignee: 'queue', work_signals: {manual_work_owner: 'worker'}};
    setLocale('en');
    expect(render(ItemAction, {props: {item}}).body).toContain('@worker is working on this ticket');
    setLocale('nl');
    expect(render(ItemAction, {props: {item}}).body).toContain('@worker werkt aan dit ticket');
  });
  it('does not offer work on closed, archived or locked tickets',()=>{
    for(const extra of [{work_signals:{closed:true}},{archived_at:'now'},{locked:true}])expect(itemAction({has_open_question:true,...extra})).toBeNull();
  });
});
