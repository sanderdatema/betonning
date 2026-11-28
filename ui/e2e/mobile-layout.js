import assert from 'node:assert/strict';

// The caller supplies a headless browser; all data and writes stay synthetic.
export default async function mobileLayout(browser, base = 'http://127.0.0.1:5199') {
  for (const language of ['en', 'nl']) {
    const page = await browser.newPage({viewport:{width:402,height:844}, isMobile:true, hasTouch:true});
    page.setDefaultTimeout(7000);
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    let answered = false;
    let created = false, moved = false;
    const item = {ref:'DEMO-1', project:'DEMO', title:'Investigate why the saved selection is missing from the current tool response',
      state:'todo', labels:[], children:[], children_detail:[], relations:{}, relations_detail:{},
      description_md:'A readable description with https://example.invalid/' + 'long'.repeat(60)};
    const question = () => ({id:1, kind:'question', author:'helper', body_md:'Which approach should we use?',
      question_options:['Proceed','Wait'], created_at:'2026-01-01T00:00:00Z', answered_at:answered?'2026-01-02T00:00:00Z':null,
      answer_text:answered?'Proceed':null});
    await page.addInitScript(language => {
      localStorage.setItem('betonning_session','1'); localStorage.setItem('hegemone_locale',language);
      // This layout fixture has no live events; avoid finite mock SSE reconnects.
      window.EventSource = class extends EventTarget { close() {} };
    }, language);
    await page.route('**/api/v1/**', async route => {
      const request = route.request();
      const path = new URL(request.url()).pathname.replace('/api/v1','');
      let data = [];
      if (path === '/session') data = {csrf_token:'synthetic'};
      else if (path === '/setup') data = {setup_required:false};
      else if (path === '/onboarding') data = {required:false};
      else if (path === '/me') data = {id:1,handle:'person',kind:'human',role:'admin'};
      else if (path === '/users') data = [{id:1,handle:'person',kind:'human',active:true},{id:2,handle:'helper',kind:'agent',active:true}];
      else if (path === '/users/me/settings') data = {};
      else if (path === '/settings/model-classes') data = {classes:['routine','standaard','complex'],mapping:{example:{routine:'small',standaard:'medium',complex:'large'}}};
      else if (path === '/projects') data = [{key:'DEMO',name:'Demonstration project with a longer name',triage_enabled:false}];
      else if (path.endsWith('/states')) data = [{name:'todo',group:'unstarted'},{name:'doing',group:'started'},{name:'done',group:'completed'}];
      else if (path.endsWith('/state-counts')) data = {todo:1};
      else if (path.endsWith('/access')) data = {type_defaults:{},agents:[]};
      else if (path === '/projects/DEMO/items') {
        if (request.method() === 'POST') { Object.assign(item,request.postDataJSON()); created = true; data = item; }
        else data = [item];
      }
      else if (path === '/items/DEMO-1') {
        if (request.method() === 'PATCH') { Object.assign(item,request.postDataJSON()); moved = item.state === 'doing'; }
        data = {...item,comments:[question()]};
      }
      else if (path === '/comments/1/answer') { answered = true; data = {}; }
      else if (path.endsWith('/subscribers')) data = {subscribers:[]};
      else if (path === '/inbox') data = {items:[{event_id:1,ref:item.ref,title:item.title,reason:'comment',actor:'helper',read:false,created_at:'2026-01-01T00:00:00Z'}]};
      else if (path === '/questions') data = [{...question(),item:{ref:item.ref,title:item.title,state:item.state}}];
      else if (path === '/overview') data = [{key:'DEMO',name:'Demonstration project with a longer name',open:1,in_progress:0,blocked:0,unassigned:1,open_questions:1,unread:1,last_activity_at:new Date().toISOString()}];
      else if (path.endsWith('/activity')) data = [{id:1,ref:item.ref,title:item.title,type:'comment.created',actor:'helper',payload:{},comment_preview:'A recent comment',created_at:'2026-01-01T00:00:00Z'}];
      else if (path.startsWith('/events')) return route.fulfill({contentType:'text/event-stream',body:': synthetic\n\n'});
      return route.fulfill({contentType:'application/json',body:JSON.stringify(data)});
    });
    const contained = async selector => {
      const box = await page.locator(selector).first().boundingBox();
      assert(box && box.x >= -1 && box.x + box.width <= (await page.viewportSize()).width + 1, `${selector} outside viewport`);
    };
    const close = async () => { await page.keyboard.press('Escape'); await page.locator('[role=dialog]').waitFor({state:'hidden'}); };
    await page.goto(`${base}/DEMO`);
    await page.locator('.card[data-ref]').waitFor();
    for (const width of [360,402]) {
      await page.setViewportSize({width,height:844});
      await page.locator('.search-input').fill('selection');
      await page.locator('.search-input').blur();
      await page.locator('.search-clear').waitFor();
      const search = await page.locator('.search').boundingBox(), filter = await page.locator('.tb-filter-btn').boundingBox();
      assert(Math.abs(search.y-filter.y)<2, 'Typing pushes the mobile filter to another row');
      for (const selector of ['.search','.search-scope','.tb-filter-btn','.column','.card']) await contained(selector);
      assert.equal(await page.locator('.search-input').evaluate(el=>getComputedStyle(el).fontSize),'16px');
      await page.locator('.search-clear').click();
      assert.equal(await page.locator('.col-add').first().evaluate(el=>getComputedStyle(el).opacity),'1');
    }
    await page.setViewportSize({width:402,height:320});
    await page.locator('.tb-filter-btn').click();
    await page.locator('.sheet').evaluate(el=>el.getAnimations().forEach(animation=>animation.finish()));
    assert((await page.locator('.sheet').boundingBox()).y >= 0, 'Filter fields clipped above short viewport');
    await page.locator('.sheet-done').click();
    await page.setViewportSize({width:402,height:844});
    await page.locator('.col-add').first().click();
    await page.getByRole('button',{name:language==='en'?'More options':'Meer opties',exact:true}).click();
    await contained('.modal');
    for (const input of await page.locator('.modal input:not([type=checkbox]):not([type=radio]),.modal textarea').all()) {
      assert(await input.evaluate(el=>parseFloat(getComputedStyle(el).fontSize)>=16), 'Small editable field triggers Safari focus zoom');
    }
    await page.locator('.modal input').first().fill('Created from the mobile form');
    await page.getByRole('button',{name:language==='en'?'Create ticket':'Ticket aanmaken',exact:true}).click();
    await page.locator('.modal').waitFor({state:'hidden'});
    assert(created, 'Mobile form did not save the ticket');
    await page.locator('.card[data-ref]').click();
    await page.locator('.dw-title').waitFor();
    await contained('.drawer-dialog');
    await page.getByRole('radio',{name:'doing',exact:true}).click();
    await page.waitForFunction(()=>document.querySelector('[role=radio][aria-checked=true]')?.textContent.trim()==='doing');
    assert(moved, 'Touch state picker did not save the move');
    await page.locator('.rail-props-toggle').click();
    assert(await page.locator('.drawer-dialog').evaluate(el=>el.scrollWidth<=el.clientWidth+1), 'Drawer properties overflow');
    await page.locator('.q-opt-btn').first().click();
    assert(!answered, 'Option bypassed confirmation');
    await page.locator('.confirm-bar button.primary').click();
    await page.locator('.q-tag').waitFor();
    assert(answered, 'Question answer was not submitted');
    await close();
    await page.locator('.nav-tab').nth(1).click();
    await page.locator('.list-row').waitFor();
    await page.locator('.list-wrap').evaluate(el=>{el.scrollLeft=el.scrollWidth;});
    assert(await page.locator('.list-wrap').evaluate(el=>el.scrollLeft>0), 'List columns cannot scroll');
    await page.locator('.nav-tab').nth(2).click();
    await page.locator('.activity-row').waitFor();
    await contained('.activity-view');
    await page.locator('.tb-inbox').click();
    await page.locator('.group').waitFor();
    await contained('.drawer-dialog');
    await page.getByRole('button',{name:language==='en'?/^Open questions ·/:/^Open vragen ·/}).click();
    await close();
    await page.locator('.tb-more').click();
    await page.getByRole('menuitem',{name:language==='en'?'Project settings':'Projectinstellingen',exact:true}).click();
    await page.locator('.ps .st-row').first().waitFor();
    assert(await page.locator('.drawer-dialog').evaluate(el=>el.scrollWidth<=el.clientWidth+1), 'Project settings overflow');
    await close();
    await page.getByRole('button',{name:'Account (@person)',exact:true}).click();
    await page.getByRole('menuitem',{name:language==='en'?'My settings':'Mijn instellingen',exact:true}).click();
    await page.locator('.us-advanced').waitFor();
    await page.locator('.us-advanced summary').click();
    assert(await page.locator('.drawer-dialog').evaluate(el=>el.scrollWidth<=el.clientWidth+1), 'User settings overflow');
    await close();
    await page.goto(`${base}/DEMO?view=overview`);
    await page.locator('.ov-card-btn').waitFor();
    await contained('.ov-view');
    assert.deepEqual(errors, [], 'Browser runtime errors');
    await page.close();
  }
}
