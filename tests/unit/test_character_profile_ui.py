"""Execute the served profile script against disposable DOM and local API doubles."""

import json
from pathlib import Path

import pytest

from tests.helpers.flat_domain_source import flat_domain_source
from tests.node_harness import run_node_script
from tests.static_app_parts import load_domain_sources_manifest
from tests.support.shell_template import expand_init_domains


ROOT = Path(__file__).resolve().parents[2]
DOMAIN_HELPER = ROOT / "tests/helpers/flat-domain-source.cjs"


def _install_profile_sync(page) -> None:
    """Run the registered profile leaf in Chromium without requiring Vite output."""
    page.add_script_tag(content=flat_domain_source("static/app/app-character-profile-sync.js"))


def run_script(assertions):
    """Observe real async listeners without a browser, remote HTTP or OAuth data."""
    bootstrap = r"""
        const fs=require('node:fs'), vm=require('node:vm'), assert=require('node:assert/strict');
        const events={}, calls=[], alerts=[];
        function element(tag='') {
            return {tag,children:[],dataset:{},events:{},textContent:'',style:{},open:false,
                appendChild(child){this.children.push(child);child.parent=this;},
                insertBefore(child,other){this.children.splice(this.children.indexOf(other),0,child);child.parent=this;},
                setAttribute(){},addEventListener(name,callback){this.events[name]=callback;},
                querySelector(selector){return this.children.find(x=>selector==='[data-profile-preview]'&&x.dataset.profilePreview);},
                showModal(){this.open=true;},close(){if(this.open){this.open=false;if(this.events.close)this.events.close();}},
                remove(){if(this.parent)this.parent.children=this.parent.children.filter(x=>x!==this);}};
        }
        const body=element('body');
        global.document={body,visibilityState:'visible',createElement:element,addEventListener(n,c){events[n]=c;}};
        global.window={t(k){return k;},confirm(){return true;},alert(v){alerts.push(v);},addEventListener(){},
            setInterval(){return 1;},clearInterval(){},dispatchEvent(){}};
        global.CustomEvent=class {constructor(name){this.name=name;}};
        global.fetch=async(path,init)=>{calls.push({path,init});return {ok:true,json:async()=>response(path,init)};};
        const uid='a'.repeat(32), profile={schemaVersion:1,name:'Synthetic',nickname:'NICKNAME',systemPrompt:'RAW SETTING',
            fields:[{key:'Literal field',value:'FIELD VALUE'}],persona:{presetId:'internal_id',promptGuidance:'SPEAKING STYLE',fields:[]}};
        const candidate={local:profile,head:{...profile,name:'Cloud Name'},local_hash:'d'.repeat(64),head_revision:2,
            dirty:true,conflict:false,renameRequired:true,apply_pending:true};
        let response=()=>{throw new Error('Unexpected local API');};
        function flatten(node){return [node,...node.children.flatMap(flatten)];}
        function choice(panel,name){return flatten(panel).find(node=>node.dataset.profileChoice===name);}
        function button(panel,label){return flatten(panel).find(node=>node.tag==='button'&&node.textContent===label);}
        async function answerPrompt(accepted) {
            await new Promise(resolve=>setImmediate(resolve));
            const panel=body.children.find(node=>node.id==='character-profile-sync-prompt');assert(panel?.open);
            await button(panel,accepted?'common.confirm':'common.cancel').events.click();
        }
        vm.runInThisContext(require(process.argv[1]).flatDomainScript('static/app/app-character-profile-sync.js'));
    """
    script = (bootstrap + assertions).replace('process.argv[1]', json.dumps(str(DOMAIN_HELPER)))
    # The script only simulates in memory, so a runner stall after it started may run it once more.
    result = run_node_script("node", script, rerun_safe=True, capture_output=True, timeout=10)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize('binding', [
    {'bindingId': 'binding', 'generation': 1, 'enabled': True},
    {'bindingId': None, 'generation': 2, 'enabled': False},
])
def test_declined_save_records_divergence_without_queueing_upload(binding):
    run_script(r"""
        (async()=>{
            response=(path)=>path.endsWith('/status')?{characters:[{displayName:'Synthetic',characterSyncId:uid,binding:BINDING}]}:
                {...candidate,head:null,conflict:false,renameRequired:false};
            const pending=window.nekoCharacterProfileSync.afterSave('Synthetic');
            await answerPrompt(false);await pending;
            assert.deepEqual(calls.map(x=>x.path),['/api/chat-sync/status','/api/chat-sync/characters/'+uid+'/profile/local']);
            assert.equal(alerts.length,0);
        })().catch(e=>{console.error(e);process.exitCode=1;});
    """.replace('BINDING', json.dumps(binding)))


@pytest.mark.parametrize('binding', [None, {'bindingId': None, 'generation': 1, 'enabled': False}])
def test_unbound_save_keeps_local_without_prompting_or_enabling_sync(binding):
    run_script(r"""
        (async()=>{
            response=path=>path.endsWith('/status')?{characters:[{displayName:'Synthetic',characterSyncId:uid,binding:BINDING}]}:
                {dirty:true};
            const pending=window.nekoCharacterProfileSync.afterSave('Synthetic');
            await new Promise(resolve=>setImmediate(resolve));
            assert.equal(body.children.length,0,'unbound local saves must not open a sync dialog');
            const timeout=setTimeout(()=>assert.fail('afterSave did not complete'),1000);
            await pending;clearTimeout(timeout);
            assert.deepEqual(alerts,[]);
            assert.equal(calls.length,1);assert.equal(calls[0].path,'/api/chat-sync/status');
        })().catch(e=>{console.error(e);process.exitCode=1;});
    """.replace('BINDING', json.dumps(binding)))


def test_approved_save_pins_saved_hash_and_cloud_revision_only():
    run_script(r"""
        (async()=>{
            response=(path)=>path.endsWith('/status')?{characters:[{displayName:'Synthetic',characterSyncId:uid,binding:{}}]}:
                {...candidate,head:null,conflict:false,renameRequired:false};
            const pending=window.nekoCharacterProfileSync.afterSave('Synthetic');await answerPrompt(true);await pending;
            assert.equal(calls.length,3);
            assert.deepEqual(JSON.parse(calls[2].init.body),{localHash:candidate.local_hash,revision:2});
        })().catch(e=>{console.error(e);process.exitCode=1;});
    """)


def test_concurrent_saves_wait_for_individual_consent_without_dropping_the_second_save():
    run_script(r"""
        (async()=>{
            const other='b'.repeat(32);
            response=path=>path.endsWith('/status')?{characters:[{displayName:'First',characterSyncId:uid,binding:{}},
                {displayName:'Second',characterSyncId:other,binding:{}}]}:{...candidate,head:null,renameRequired:false,apply_pending:false};
            const first=window.nekoCharacterProfileSync.afterSave('First');
            const second=window.nekoCharacterProfileSync.afterSave('Second');
            await answerPrompt(false);
            assert(!calls.some(call=>call.path.endsWith('/profile/approve')));
            await answerPrompt(true);await Promise.all([first,second]);
            const approved=calls.filter(call=>call.path.endsWith('/profile/approve'));
            assert.equal(approved.length,1);assert.equal(approved[0].path,'/api/chat-sync/characters/'+other+'/profile/approve');
            assert.deepEqual(JSON.parse(approved[0].init.body),{localHash:candidate.local_hash,revision:2});
        })().catch(e=>{console.error(e);process.exitCode=1;});
    """)


def test_concurrent_error_notice_is_shown_after_the_existing_confirmation():
    run_script(r"""
        (async()=>{
            response=path=>path.endsWith('/status')?{characters:[{displayName:'Synthetic',characterSyncId:uid,binding:{}}]}:
                {...candidate,head:null,renameRequired:false,apply_pending:false};
            const save=window.nekoCharacterProfileSync.afterSave('Synthetic');
            await new Promise(resolve=>setImmediate(resolve));
            const failed=window.nekoCharacterProfileSync.afterSave('Unavailable');
            response=()=>{throw new Error('Offline');};
            await answerPrompt(false);await save;
            await new Promise(resolve=>setImmediate(resolve));
            const notice=body.children[0];assert(notice.open);
            assert(flatten(notice).some(node=>node.textContent==='chatSync.profileSaveFailed'));
            await button(notice,'chatSync.close').events.click();await failed;
        })().catch(e=>{console.error(e);process.exitCode=1;});
    """)


def test_poll_retries_a_conflict_that_was_blocked_by_a_late_upload_prompt():
    run_script(r"""
        (async()=>{
            const other='b'.repeat(32);let release;
            response=path=>{
                if(path.endsWith('/status'))return{characters:[{displayName:'Conflict',characterSyncId:uid,binding:{profile:{
                    conflict:true,local_hash:candidate.local_hash,head_revision:2}}},{displayName:'Saving',characterSyncId:other,binding:{}}]};
                if(path.includes(uid))return new Promise(resolve=>{release=resolve;});
                return {...candidate,head:null,renameRequired:false,apply_pending:false};
            };
            const polling=window.nekoCharacterProfileSync.poll();await new Promise(resolve=>setImmediate(resolve));
            const saving=window.nekoCharacterProfileSync.afterSave('Saving');await new Promise(resolve=>setImmediate(resolve));
            release(candidate);await polling;
            await answerPrompt(false);await saving;
            const retry=window.nekoCharacterProfileSync.poll();await new Promise(resolve=>setImmediate(resolve));release(candidate);await retry;
            assert.equal(body.children[0]?.id,'character-profile-sync-dialog');assert(body.children[0].open);
        })().catch(e=>{console.error(e);process.exitCode=1;});
    """)


@pytest.mark.parametrize('changed_field', ['local_hash', 'head_revision'])
def test_poll_backs_off_unreadable_conflict_and_retries_when_its_version_changes(changed_field):
    run_script(r"""
        (async()=>{
            const other='b'.repeat(32), warnings=[];
            Date.now=()=>1000;
            const broken={conflict:true,local_hash:candidate.local_hash,head_revision:2};
            window.showMessage=message=>warnings.push(message);
            window.nekoChatSync={describeError:error=>error};
            response=path=>{
                if(path.endsWith('/status'))return{characters:[{characterSyncId:uid,binding:{profile:broken}},
                    {displayName:'Later',characterSyncId:other,syncSetupError:'setup-failed',syncSetupDiagnostic:'needs-recovery',
                        binding:{profile:{conflict:true,local_hash:candidate.local_hash,head_revision:2}}}]};
                if(path.includes(uid))throw new Error('chat_sync_writer_recovery_required');
                return candidate;
            };
            const localCalls=()=>calls.filter(call=>call.path.includes(uid)&&call.path.endsWith('/profile/local'));
            await window.nekoCharacterProfileSync.poll();
            assert.equal(localCalls().length,1);assert.equal(body.children.length,0);
            await window.nekoCharacterProfileSync.poll();
            assert.equal(localCalls().length,1);
            assert.deepEqual(warnings,['chatSync.setupNeedsSave\nsetup-failed','needs-recovery']);
            assert.equal(body.children[0]?.id,'character-profile-sync-dialog');assert(body.children[0].open);
            assert(calls.some(call=>call.path.includes(other)&&call.path.endsWith('/profile/local')));
            await choice(body.children[0],'close').events.click();
            await window.nekoCharacterProfileSync.poll();assert.equal(localCalls().length,1);
            broken[CHANGED_FIELD]=CHANGED_FIELD==='local_hash'?'e'.repeat(64):3;
            await window.nekoCharacterProfileSync.poll();assert.equal(localCalls().length,2);
            await window.nekoCharacterProfileSync.poll();assert.equal(localCalls().length,2);
            assert.equal(warnings.length,2);
        })().catch(e=>{console.error(e);process.exitCode=1;});
    """.replace('CHANGED_FIELD', json.dumps(changed_field)))


def test_poll_retries_recovered_conflict_after_backoff_without_a_version_change():
    run_script(r"""
        (async()=>{
            let now=1000, unavailable=true;
            Date.now=()=>now;
            response=path=>{
                if(path.endsWith('/status'))return{characters:[{characterSyncId:uid,binding:{profile:{
                    conflict:true,local_hash:candidate.local_hash,head_revision:2}}}]};
                if(unavailable)throw new Error('Temporary read failure');
                return candidate;
            };
            const localCalls=()=>calls.filter(call=>call.path.endsWith('/profile/local'));
            await window.nekoCharacterProfileSync.poll();assert.equal(localCalls().length,1);
            unavailable=false;now+=59999;
            await window.nekoCharacterProfileSync.poll();assert.equal(localCalls().length,1);
            now+=1;
            await window.nekoCharacterProfileSync.poll();assert.equal(localCalls().length,2);
            assert.equal(body.children[0]?.id,'character-profile-sync-dialog');assert(body.children[0].open);
            await choice(body.children[0],'close').events.click();now+=60000;
            await window.nekoCharacterProfileSync.poll();assert.equal(localCalls().length,2);
            assert.equal(body.children.length,0);
        })().catch(e=>{console.error(e);process.exitCode=1;});
    """)


def test_prompt_without_translation_loader_does_not_block_future_dialogs():
    run_script(r"""
        (async()=>{
            delete window.t;
            response=path=>path.endsWith('/status')?{characters:[{displayName:'Synthetic',characterSyncId:uid,binding:{}}]}:
                {...candidate,head:null,renameRequired:false,apply_pending:false};
            const save=window.nekoCharacterProfileSync.afterSave('Synthetic');await new Promise(resolve=>setImmediate(resolve));
            const panel=body.children[0];assert(panel?.open);await button(panel,'cancel').events.click();await save;
            await window.nekoCharacterProfileSync.review(uid,candidate);assert(body.children[0]?.open);
        })().catch(e=>{console.error(e);process.exitCode=1;});
    """)


def test_open_dialog_rolls_back_state_when_show_modal_fails():
    run_script(r"""
        (async()=>{
            let remainingFailures=1;
            const create=document.createElement;
            document.createElement=tag=>{
                const node=create(tag);
                if(tag==='dialog'){
                    const originalShowModal=node.showModal;
                    node.showModal=function(){
                        if(remainingFailures>0){remainingFailures-=1;throw new Error('modal_unavailable');}
                        return originalShowModal.call(this);
                    };
                }
                return node;
            };
            await assert.rejects(()=>window.nekoCharacterProfileSync.review(uid,candidate),/modal_unavailable/);
            assert.equal(body.children.length,0);
            const opened=await window.nekoCharacterProfileSync.review(uid,candidate);
            assert.equal(opened,true);
            assert.equal(body.children[0]?.id,'character-profile-sync-dialog');
            assert.equal(body.children[0]?.open,true);
            await choice(body.children[0],'close').events.click();
            assert.equal(body.children.length,0);
            response=()=>({characters:[]});
            await window.nekoCharacterProfileSync.cloudImport();
            assert.equal(body.children[0]?.id,'character-profile-sync-dialog');
            assert.equal(body.children[0]?.open,true);
        })().catch(e=>{console.error(e);process.exitCode=1;});
    """)


def test_after_save_swallows_fallback_prompt_failure_and_preserves_local_save():
    core_upload = ROOT / "static/js/character_card_manager/core-and-upload.js"
    run_script(r"""
        (async()=>{
            const coreSource=fs.readFileSync(CORE_UPLOAD,'utf8').replace(/\r\n/g,'\n');
            const start=coreSource.indexOf('\nfunction showMessage(');
            const end=coreSource.indexOf('\n}\n',start);
            assert(start>0&&end>start,'showMessage definition not found');
            vm.runInThisContext(coreSource.slice(start+1,end+2));
            window.showMessage=showMessage;
            document.getElementById=id=>flatten(body).find(node=>node.id===id)||null;
            global.requestAnimationFrame=fn=>fn();
            global.setTimeout=()=>1;
            const create=document.createElement;
            document.createElement=tag=>{
                const node=create(tag);
                node.attributes={};
                node.setAttribute=(k,v)=>{node.attributes[k]=v;};
                node.classList={add(){},remove(){}};
                Object.defineProperty(node,'parentElement',{get(){return this.parent;}});
                Object.defineProperty(node,'parentNode',{get(){return this.parent;}});
                node.removeChild=child=>{node.children=node.children.filter(x=>x!==child);};
                if(tag==='dialog'){
                    node.showModal=()=>{throw new Error('modal_unavailable');};
                }
                return node;
            };
            assert.equal(window.showMessage('ignored','warning'),null);

            response=()=>{throw new Error('Offline');};
            await window.nekoCharacterProfileSync.afterSave('Synthetic');
            assert.equal(body.children.filter(node=>node.tag==='dialog').length,0);
            const area=document.getElementById('message-area');
            assert(area,'fallback toast container should be mounted');
            assert.equal(area.children.length,1);
            assert.equal(area.children[0].className,'ccm-toast-card ccm-toast-import-error');
            assert.equal(area.children[0].attributes.role,'alert');
            assert(flatten(area.children[0]).some(node=>node.textContent==='chatSync.profileSaveFailed'));

            response=path=>path.endsWith('/status')?{characters:[{displayName:'Synthetic',characterSyncId:uid,binding:{}}]}:
                {...candidate,conflict:true};
            await window.nekoCharacterProfileSync.afterSave('Synthetic');
            assert.equal(body.children.filter(node=>node.tag==='dialog').length,0);
            assert.equal(area.children.length,2);

            window.showMessage=()=>{throw new Error('toast_unavailable');};
            await window.nekoCharacterProfileSync.afterSave('Synthetic');
            assert.equal(body.children.filter(node=>node.tag==='dialog').length,0);
        })().catch(e=>{console.error(e);process.exitCode=1;});
    """.replace('CORE_UPLOAD', json.dumps(str(core_upload))))


@pytest.mark.parametrize('theme,hover', [('light', False), ('light', True), ('dark', False), ('dark', True)])
def test_sync_dialog_buttons_keep_the_library_look(theme, hover):
    """chat_sync.css only relaxes the height of long labels; colour and fill stay the library's."""
    from playwright.sync_api import sync_playwright

    look = "node=>{const s=getComputedStyle(node);return [s.color,s.backgroundImage,s.backgroundColor,s.borderTopColor,s.borderTopLeftRadius];}"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            page.set_content(f'<html data-theme="{theme}"><body><button class="nk-btn nk-btn--primary">Library</button>'
                             '<dialog id="chat-sync-dialog" open>'
                             '<button class="chat-sync-button nk-btn nk-btn--primary">Cloud model</button>'
                             '<button class="chat-sync-recover nk-btn nk-btn--primary">Recover</button></dialog>'
                             '<dialog id="character-profile-sync-dialog" open><button class="chat-sync-button nk-btn nk-btn--primary">Import</button><p class="chat-sync-status" role="status">Saved</p></dialog>'
                             '<dialog id="character-profile-sync-prompt" open><button class="chat-sync-button nk-btn nk-btn--primary">Confirm</button></dialog></body></html>')
            # The served order: index.css and character_card_manager.css import chat_sync.css first.
            for stylesheet in ('chat_sync', 'neko-ui'):
                page.add_style_tag(path=str(ROOT / f'static/css/{stylesheet}.css'))
            # Disjoint native dialog fixtures overlap by default; position only this test's hosts.
            page.add_style_tag(content='dialog{position:relative !important;inset:auto !important;margin:20px !important}*{transition:none !important;animation:none !important}')
            assert page.get_by_role('status').is_visible()
            library = page.locator('body > button')
            if hover:
                library.hover()
            expected = library.evaluate(look)
            assert 'gradient' in expected[1]
            for button in page.locator('dialog button').all():
                if hover:
                    button.hover()
                assert button.evaluate(look) == expected
        finally:
            browser.close()


def test_preview_is_readable_inert_persona_and_remote_rename_needs_confirmation():
    run_script(r"""
        (async()=>{
            await window.nekoCharacterProfileSync.review(uid,candidate);const panel=body.children[0];
            const shown=flatten(panel).map(x=>x.textContent).join('\n');
            for(const value of ['NICKNAME','RAW SETTING','FIELD VALUE','SPEAKING STYLE'])assert(shown.includes(value));
            for(const value of ['schemaVersion','internal_id','local_hash','operationId'])assert(!shown.includes(value));
            assert.equal(calls.length,0);
            const declined=choice(panel,'remote').events.click();await answerPrompt(false);await declined;
            assert.equal(calls.length,0);assert(panel.open);
            response=()=>({});const accepted=choice(panel,'remote').events.click();await answerPrompt(true);await accepted;
            assert.deepEqual(JSON.parse(calls[0].init.body),{choice:'remote',localHash:candidate.local_hash,revision:2,confirmRename:true});
            assert(!panel.open);
        })().catch(e=>{console.error(e);process.exitCode=1;});
    """)


def test_dismissed_async_rename_cannot_resolve_a_replaced_profile_dialog():
    run_script(r"""
        (async()=>{
            await window.nekoCharacterProfileSync.review(uid,candidate);const first=body.children[0];
            const pending=choice(first,'remote').events.click();first.close();
            await answerPrompt(true);await pending;assert.deepEqual(calls,[]);
            await window.nekoCharacterProfileSync.review(uid,candidate);assert(body.children[0].open);
        })().catch(e=>{console.error(e);process.exitCode=1;});
    """)


@pytest.mark.parametrize('theme,language,width,entry', [
    ('light', 'zh-CN', 1280, 'character_card_manager'),
    ('dark', 'ru', 375, 'character_card_manager'),
    ('light', 'en', 375, 'index'),
    ('dark', 'zh-TW', 1280, 'index'),
])
def test_sync_prompts_share_the_served_skin_and_keep_keyboard_and_consent(theme, language, width, entry):
    """Real served components stay readable/clickable on the transparent host and card page."""
    from playwright.sync_api import sync_playwright

    labels = json.loads((ROOT / 'static/locales' / (language + '.json')).read_text(encoding='utf-8'))
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={'width': width, 'height': 700})
            page.route('**/*', lambda route: route.abort())
            page.set_content(f'<html data-theme="{theme}"><body></body></html>')
            for stylesheet in ('chat_sync', entry, 'dark-mode', 'neko-ui'):
                page.add_style_tag(path=str(ROOT / 'static/css' / (stylesheet + '.css')))
            page.evaluate("""labels=>{
                window.t=key=>key.split('.').reduce((value,part)=>value?.[part],labels)||key;
                window.setInterval=()=>1;
                window.writes=[];
                window.fetch=async(path,init)=>{
                    if(init?.method==='POST'&&!path.endsWith('/profile/local'))window.writes.push({path,body:JSON.parse(init.body)});
                    if(path==='/api/chat-sync/status')return {ok:true,json:async()=>({characters:[{displayName:'Local',characterSyncId:'a'.repeat(32),binding:{bindingId:'binding',generation:1,enabled:true}}]})};
                    if(path.endsWith('/profile/local'))return {ok:true,json:async()=>({dirty:true,conflict:false,renameRequired:false,local_hash:'b'.repeat(64),head_revision:1})};
                    return {ok:!path.endsWith('/cloud/characters'),json:async()=>({detail:'chat_sync_unavailable'})};
                };
            }""", labels)
            _install_profile_sync(page)
            # The Pet and Chat preloads collect .neko-dialog and [role="dialog"] respectively.
            # A browser click alone bypasses Windows' native input region.
            desktop_panel = '.neko-dialog[role="dialog"]:not(.neko-dialog-overlay)'
            page.evaluate("()=>{window.saved=window.nekoCharacterProfileSync.afterSave('Local');}")
            prompt = page.locator('#character-profile-sync-prompt')
            prompt.wait_for(state='visible')
            assert prompt.evaluate('(node,selector)=>node.matches(selector)', desktop_panel)
            prompt.get_by_role('button', name=labels['common']['cancel'], exact=True).click()
            page.evaluate('window.saved')
            assert page.locator(desktop_panel).count() == 0
            assert page.evaluate('window.writes') == []
            page.evaluate('window.nekoCharacterProfileSync.cloudImport()')
            modal = page.locator('#character-profile-sync-dialog')
            assert modal.evaluate('(node,selector)=>node.matches(selector)', desktop_panel)
            assert modal.get_by_role('status').inner_text() == labels['chatSync']['profileSaveFailed']
            # The library's popup (neko-ui.css) draws it, also over the old night rule for .neko-dialog.
            assert modal.evaluate('(node)=>getComputedStyle(node).borderRadius') == '36px'
            assert 'gradient' in modal.evaluate('(node)=>getComputedStyle(node).backgroundImage')
            bounds = modal.bounding_box()
            assert bounds['x'] >= 0 and bounds['x'] + bounds['width'] <= width
            assert bounds['y'] >= 0 and bounds['y'] + bounds['height'] <= 700
            modal.locator('.chat-sync-actions button').click()
            modal.wait_for(state='detached')
            page.evaluate("""()=>{
                const local={name:'Local',nickname:'',systemPrompt:'x'.repeat(3000),fields:[],persona:null};
                return window.nekoCharacterProfileSync.review('a'.repeat(32),{local,head:{...local,name:'Remote'},
                    local_hash:'b'.repeat(64),head_revision:2,conflict:true,renameRequired:true});
            }""")
            modal.locator('[data-profile-choice="remote"]').click()
            assert prompt.is_visible()
            assert page.evaluate('window.writes') == []
            prompt.press('Escape')
            prompt.wait_for(state='detached')
            assert modal.is_visible()
            assert page.evaluate('document.activeElement.dataset.profileChoice') == 'remote'
            assert page.evaluate('window.writes') == []
            modal.locator('[data-profile-choice="remote"]').click()
            prompt.get_by_role('button', name=labels['common']['confirm'], exact=True).click()
            page.wait_for_function('window.writes.length===1')
            assert page.evaluate('window.writes[0].body') == {
                'choice': 'remote', 'localHash': 'b' * 64, 'revision': 2, 'confirmRename': True,
            }
            assert page.locator('dialog[open]').count() == 0
        finally:
            browser.close()


def test_late_resolve_receipt_never_closes_a_new_dialog():
    run_script(r"""
        (async()=>{
            let release;global.fetch=async()=>{await new Promise(resolve=>release=resolve);return {ok:true,json:async()=>({})};};
            await window.nekoCharacterProfileSync.review(uid,candidate);const first=body.children[0];
            const pending=choice(first,'local').events.click();first.close();
            await window.nekoCharacterProfileSync.review(uid,candidate);const second=body.children[0];assert.notEqual(first,second);
            release();await pending;assert(second.open);assert.equal(body.children[0],second);
        })().catch(e=>{console.error(e);process.exitCode=1;});
    """)


def test_reimport_removes_deleted_hint_only_after_success():
    run_script(r"""
        (async()=>{
            let retry=false;
            response=path=>{
                if(path.endsWith('/characters'))return {characters:[{characterSyncId:uid,displayName:'Role',locallyDeleted:true}]};
                if(path.endsWith('/profile'))return {profile,revision:3,profileHash:'e'.repeat(64)};
                if(!retry)throw new Error('failed');
                return {displayName:'Role',existing:false};
            };
            await window.nekoCharacterProfileSync.cloudImport();const panel=body.children[0];
            await button(panel,'chatSync.cloudRoleLocallyDeleted').events.click();
            const hint=()=>flatten(panel).some(n=>n.textContent==='chatSync.cloudLocallyDeletedHint');
            const create=button(panel,'chatSync.cloudCreate');
            await create.events.click();assert(hint());
            retry=true;await create.events.click();assert(!hint());assert(button(panel,'Role'));
            assert(flatten(panel).find(n=>n.dataset.cloudAction==='delete').disabled);
        })().catch(e=>{console.error(e);process.exitCode=1;});
    """)


def test_reimport_updates_reselected_preview_without_touching_another_role():
    run_script(r"""
        (async()=>{
            const other='b'.repeat(32);
            let finish;
            response=path=>{
                if(path.endsWith('/characters'))return {characters:[
                    {characterSyncId:uid,displayName:'Role',locallyDeleted:true},
                    {characterSyncId:other,displayName:'Other'}]};
                if(path.endsWith('/profile'))return {profile,revision:3,profileHash:'e'.repeat(64)};
                return new Promise(resolve=>finish=resolve);
            };
            await window.nekoCharacterProfileSync.cloudImport();const panel=body.children[0];
            const choose=button(panel,'chatSync.cloudRoleLocallyDeleted');
            const del=()=>flatten(panel).find(n=>n.dataset.cloudAction==='delete');
            await choose.events.click();
            const pending=button(panel,'chatSync.cloudCreate').events.click();
            await button(panel,'Other').events.click();assert(!del().disabled);
            await choose.events.click();
            const current=del();
            finish({displayName:'Role',existing:false});await pending;
            assert(!flatten(panel).some(n=>n.textContent==='chatSync.cloudLocallyDeletedHint'));
            assert(current.disabled);assert(button(panel,'Role'));
            await button(panel,'Other').events.click();assert(!del().disabled);
        })().catch(e=>{console.error(e);process.exitCode=1;});
    """)


def test_cloud_role_is_not_created_by_listing_or_preview():
    run_script(r"""
        (async()=>{
            let refreshed=0;window.loadCharacterCards=async()=>refreshed++;
            response=(path)=>path.endsWith('/characters')?{characters:[{characterSyncId:uid,displayName:'Cloud Role'}]}:
                path.endsWith('/profile')?{profile,revision:3,profileHash:'e'.repeat(64)}:{displayName:'Synthetic',existing:false};
            await window.nekoCharacterProfileSync.cloudImport();const panel=body.children[0];
            assert.equal(calls.length,1);assert.equal(calls[0].path,'/api/chat-sync/cloud/characters');
            await button(panel,'Cloud Role').events.click();assert.equal(calls.length,2);
            assert(flatten(panel).some(x=>x.textContent.includes('RAW SETTING')));
            await button(panel,'chatSync.cloudCreate').events.click();assert.equal(calls.length,3);
            assert.deepEqual(JSON.parse(calls[2].init.body),{revision:3,profileHash:'e'.repeat(64)});
            assert.equal(calls[2].path,'/api/chat-sync/cloud/characters/'+uid+'/import');
            assert.equal(refreshed,1);
        })().catch(e=>{console.error(e);process.exitCode=1;});
    """)


@pytest.mark.parametrize("choice,success", [("remote", True), ("remote", False), ("local", True)])
def test_review_refreshes_cards_only_after_remote_apply_without_replacing_draft(choice, success):
    """A confirmed remote save refreshes the existing list callback, never the editor page."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            # Synthetic DOM/API boundaries cannot reach user roles or the running service.
            page.route("**/*", lambda route: route.abort())
            page.set_content('<div id="chara-cards-container"><span class="card-name">Synthetic</span></div>'
                             '<div class="catgirl-panel-overlay"><textarea id="draft">Unsaved synthetic draft</textarea></div>')
            page.add_style_tag(path=str(ROOT / "static/css/index.css"))
            page.add_style_tag(path=str(ROOT / "static/css/chat_sync.css"))
            page.evaluate("""success => {
                window.t = key => key;
                window.refreshCount = 0;
                window.loadCharacterCards = async () => {
                    window.refreshCount++;
                    document.querySelector('.card-name').textContent = 'Cloud Name';
                };
                window.fetch = async () => ({ok: success, json: async () => success ? {} : {detail: 'profile_revision_conflict'}});
            }""", success)
            page.add_script_tag(path=str(ROOT / "static/avatar/avatar-ui-icons.js"))
            _install_profile_sync(page)
            page.evaluate("""async () => {
                const local = {schemaVersion: 1, name: 'Synthetic', nickname: '', systemPrompt: '', fields: [], persona: null};
                await window.nekoCharacterProfileSync.review('a'.repeat(32), {local, head: {...local, name: 'Cloud Name'},
                    local_hash: 'b'.repeat(64), head_revision: 2, conflict: true, renameRequired: true});
            }""")
            # The header icon comes from the registry, drawn as soon as the dialog opens.
            drawn = page.locator('#character-profile-sync-dialog .chat-sync-dialog-header svg[data-nk-icon="x"]')
            assert drawn.evaluate("node => node.childElementCount > 0")
            page.locator(f'[data-profile-choice="{choice}"]').click()
            if choice == "remote":
                page.locator('#character-profile-sync-prompt').get_by_role('button', name='common.confirm', exact=True).click()
            if success:
                page.wait_for_function("!document.querySelector('dialog[open]')")
            else:
                page.locator('dialog [role="status"]').get_by_text("chatSync.profileChanged", exact=True).wait_for()
            expected = int(success and choice == "remote")
            assert page.evaluate("window.refreshCount") == expected
            assert page.locator(".card-name").text_content() == ("Cloud Name" if expected else "Synthetic")
            assert page.locator("#draft").input_value() == "Unsaved synthetic draft"
            assert page.locator(".catgirl-panel-overlay").count() == 1
        finally:
            browser.close()


def test_all_served_entrypoints_and_eight_locales_cover_profile_labels():
    """The shell must register the domain and activate it on every profile page."""
    assert "app-character-profile-sync" in load_domain_sources_manifest()["domains"]
    for filename in ("index.html", "chat.html", "character_card_manager.html"):
        template = (ROOT / "templates" / filename).read_text(encoding="utf-8")
        assert 'data-init-domain="app-character-profile-sync"' in expand_init_domains(template)
    locales = [json.loads((ROOT / "static/locales" / (language + ".json")).read_text(encoding="utf-8"))["chatSync"]
               for language in ("en", "es", "ja", "ko", "pt", "ru", "zh-CN", "zh-TW")]
    assert all(locale.keys() == locales[0].keys() for locale in locales)
    for key in (
        "profileConflict", "profileNeedsBinding", "profileStyle", "profileName",
        "cloudNameConflict", "cloudCreate", "cloudDeleteRole", "cloudDeleteConfirmTitle",
        "cloudDeleteConfirmMessage", "cloudDeleteConfirmAction", "cloudDeleted",
        "cloudDeleteFailed", "cloudDeleteBoundForbidden", "cloudRoleLocallyDeleted",
        "cloudLocallyDeletedHint",
    ):
        assert all(locale[key] for locale in locales)


@pytest.mark.parametrize('enabled', [True, False])
def test_card_save_uses_one_choice_without_a_second_profile_confirmation(enabled):
    run_script(r"""
        (async()=>{
            let asked=0;const messages=[];
            window.confirm=()=>{asked++;throw new Error('Unexpected second confirmation');};
            window.showMessage=(text,kind)=>messages.push({text,kind});
            response=path=>path.endsWith('/status')?{characters:[{displayName:'Synthetic',characterSyncId:uid}]}:{};
            await window.nekoCharacterProfileSync.afterCardSave('Synthetic',ENABLED);
            assert.equal(asked,0);assert.equal(alerts.length,0);assert.equal(calls.length,2);
            assert.equal(calls[1].path,'/api/chat-sync/characters/'+uid+'/sync-choice');
            assert.deepEqual(JSON.parse(calls[1].init.body),{enabled:ENABLED,includeHistory:true});
            assert.equal(messages[0].text,'chatSync.syncChoiceSaved');
        })().catch(e=>{console.error(e);process.exitCode=1;});
    """.replace('ENABLED', json.dumps(enabled)))


@pytest.mark.parametrize('enabled,loading', [(False, False), (True, False), (True, True)])
def test_card_save_freezes_known_sync_choice_before_async_work(enabled, loading):
    """Late checkbox edits or preference loading cannot enlarge the clicked Save's consent."""
    run_script(r"""(async()=>{
        const source=fs.readFileSync(CARD_SOURCE,'utf8');
        vm.runInThisContext(source.slice(source.indexOf('async function saveCatgirlFromPanel('),
            source.indexOf('async function ensureCanModifyCardsOutsideVoiceMode(')));
        const toggle={checked:ENABLED,disabled:LOADING}, name={value:'Synthetic',readOnly:true};
        let releaseVoices,releaseChoice;
        const form={dataset:{},parentNode:{},_previousVoiceId:'',
            _voicesLoadPromise:new Promise(resolve=>{releaseVoices=resolve;}),
            _chatSyncLoadPromise:new Promise(resolve=>{releaseChoice=resolve;}),
            querySelector(selector){return selector.includes('chat_sync_enabled')?toggle:
                selector.includes('档案名')?name:selector.includes('voice_id')?{value:''}:null;}};
        global.ensureSafeExistingCharacterPathName=async()=>true;
        global.collectCharacterFields=()=>({data:{'档案名':'Synthetic'},fieldOrder:[]});
        global.attachCharacterFieldOrderPayload=()=>{};
        global.buildLocalCatgirlRawData=(_name,data)=>data;
        global.syncCharacterCardCache=()=>{};
        global.setLocalRawDataFieldOrder=()=>{};
        global.mergeFreshCatgirlRawDataWithLocal=(_fresh,local)=>local;
        global.buildCatgirlDetailForm=()=>{};
        global.loadCharacterData=async()=>({'猫娘':{Synthetic:{}}});
        global.loadCharacterCards=async()=>{};
        global.showMessage=window.showMessage=()=>{};
        response=path=>path.endsWith('/status')?{characters:[{displayName:'Synthetic',characterSyncId:uid}]}:{};
        const saving=saveCatgirlFromPanel(form,'Synthetic',false);
        // Resolve the original preference and edit the switch while voice loading still blocks saving.
        toggle.checked=!ENABLED;toggle.disabled=false;releaseChoice();releaseVoices();
        assert.equal(await saving,true);
        const grants=calls.filter(call=>call.path.endsWith('/sync-choice'));
        assert.equal(grants.length,LOADING?0:1);
        if(!LOADING)assert.deepEqual(JSON.parse(grants[0].init.body),{enabled:ENABLED,includeHistory:true});
    })().catch(e=>{console.error(e);process.exitCode=1;});
    """.replace('CARD_SOURCE', json.dumps(str(ROOT / 'static/js/character_card_manager/card-form-and-actions.js')))
        .replace('ENABLED', json.dumps(enabled)).replace('LOADING', json.dumps(loading)))


@pytest.mark.parametrize('is_new,binding,choice,expected', [
    (True, None, None, False), (False, None, None, False),
    (False, {'enabled': False}, False, False), (False, None, False, False),
    (False, {'enabled': False, 'bindingId': None, 'generation': 1}, True, True),
])
def test_real_card_switch_is_compact_defaults_from_saved_state_and_has_no_long_hint(is_new, binding, choice, expected):
    from playwright.sync_api import sync_playwright
    source = (ROOT / 'static/js/character_card_manager/card-form-and-actions.js').read_text(encoding="utf-8")
    start = source.index("    {\n        const row = document.createElement('div');")
    switch_code = source[start:source.index('    const btnArea', start)]
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={'width': 375, 'height': 700}, reduced_motion='reduce')
            page.route('**/*', lambda route: route.abort())
            page.set_content('<div class="settings-form-layout panel-tab-settings"><form id="test-card"></form></div>')
            page.add_style_tag(path=str(ROOT / 'static/css/character_card_manager.css'))
            page.evaluate("""role => {
                window.t=key=>key==='chatSync.newRoleSync'?'Sync character and chats (including history)':key;
                window.setInterval=()=>1;window.fetchCalls=[];
                window.fetch=async path=>{fetchCalls.push(path);return {ok:true,json:async()=>({characters:[role]})};};
            }""", {'displayName': 'Synthetic', 'characterSyncId': 'a' * 32, 'binding': binding, 'syncEnabled': choice})
            _install_profile_sync(page)
            page.evaluate("""async ({code,isNew})=>{
                const form=document.querySelector('form');
                new Function('form','isNew','name',code)(form,isNew,'Synthetic');
                await form._chatSyncLoadPromise;
            }""", {'code': switch_code, 'isNew': is_new})
            toggle=page.get_by_role('switch')
            assert toggle.is_checked() == expected and toggle.is_enabled()
            assert page.locator('.character-chat-sync-row').inner_text().splitlines()[0] == 'Sync character and chats (including history)'
            # The existing advanced recovery entry remains available on saved cards.
            assert page.get_by_text('chatSync.moreOptions').count() == (0 if is_new else 1)
            assert page.locator('.character-chat-sync-row').bounding_box()['height'] < 80
            # The name stays on one line, however long it is; hovering scrolls it (neko-ui.js).
            assert page.locator('.character-chat-sync-label').evaluate("el => getComputedStyle(el).whiteSpace") == 'nowrap'
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            toggle.focus();toggle.press('Space')
            assert toggle.is_checked() != expected
            assert page.evaluate('fetchCalls') == ([] if is_new else ['/api/chat-sync/status'])
        finally:
            browser.close()


def test_card_save_keeps_local_success_when_sync_choice_cannot_be_applied():
    run_script(r"""
        (async()=>{
            const messages=[];window.confirm=()=>{throw new Error('Unexpected confirmation');};
            window.showMessage=(text,kind)=>messages.push({text,kind});
            response=path=>path.endsWith('/status')?{characters:[{displayName:'Synthetic',characterSyncId:uid}]}:
                (()=>{throw new Error('synthetic failure');})();
            await window.nekoCharacterProfileSync.afterCardSave('Synthetic',true);
            assert.equal(calls.length,2);
            assert.equal(messages[0].kind,'warning');assert.equal(alerts.length,0);
        })().catch(e=>{console.error(e);process.exitCode=1;});
    """)


def test_card_save_explains_required_recovery_and_poll_explains_the_setup_failure():
    """Saved consent must not look like a successful sync while the binding is blocked."""
    run_script(r"""(async()=>{
        const messages=[];
        window.showMessage=(text,kind)=>messages.push({text,kind});
        window.nekoChatSync={describeError:error=>'reason:'+error};
        response=path=>path.endsWith('/status')?{characters:[{displayName:'Synthetic',characterSyncId:uid,
            binding:{writerRecoveryRequired:true}}]}:{};
        await window.nekoCharacterProfileSync.afterCardSave('Synthetic',true);
        assert.deepEqual(messages,[{text:'reason:chat_sync_writer_recovery_required',kind:'warning'}]);
        assert.equal(calls.length,2);
        response=()=>({characters:[{displayName:'Synthetic',characterSyncId:uid,
            syncSetupError:'chat_sync_account_mismatch'}]});
        await window.nekoCharacterProfileSync.poll();
        await window.nekoCharacterProfileSync.poll();
        assert.deepEqual(messages[1],{text:'chatSync.setupNeedsSave\nreason:chat_sync_account_mismatch',kind:'warning'});
        assert.equal(messages.length,2);
    })().catch(e=>{console.error(e);process.exitCode=1;});
    """)


def test_card_save_before_choice_load_preserves_previous_consent_without_warning():
    """A pending status read is not a failed sync save or new consent."""
    run_script(r"""(async()=>{
        const messages=[];window.showMessage=(text,kind)=>messages.push({text,kind});
        await window.nekoCharacterProfileSync.afterCardSave('Synthetic',undefined);
        assert.deepEqual(calls,[]);assert.deepEqual(messages,[]);assert.deepEqual(alerts,[]);
    })().catch(e=>{console.error(e);process.exitCode=1;});
    """)


@pytest.mark.parametrize('code', ['chat_sync_account_mismatch', 'unrecognized_setup_error'])
def test_setup_warning_identifies_the_role_and_unknown_errors_explain_resaving(code):
    run_script(r"""(async()=>{
        const messages=[];
        window.t=(key,values={})=>key+(values.name?':'+values.name:'');
        window.showMessage=(text,kind)=>messages.push({text,kind});
        window.nekoChatSync={describeError:code=>code==='chat_sync_account_mismatch'?'account mismatch':'chatSync.errorUnknown'};
        response=()=>({characters:[{displayName:'First',characterSyncId:uid,syncSetupError:CODE},
            {displayName:'Second',characterSyncId:'b'.repeat(32),syncSetupError:CODE}]});
        await window.nekoCharacterProfileSync.poll();
        assert.equal(messages.length,2);
        assert(messages[0].text.includes('setupNeedsSave:First'));
        assert(messages[1].text.includes('setupNeedsSave:Second'));
        assert(!messages.some(item=>item.text.includes('errorUnknown')));
    })().catch(e=>{console.error(e);process.exitCode=1;});
    """.replace('CODE', json.dumps(code)))


@pytest.mark.parametrize('enabled, backup_busy', [(True, False), (False, False), (True, True)])
def test_card_save_rebuilt_switch_shows_the_choice_saved_by_the_same_click(enabled, backup_busy):
    """The real form must not read old consent before its Save persists the switch."""
    from playwright.sync_api import sync_playwright

    source = (ROOT / 'static/js/character_card_manager/card-form-and-actions.js').read_text(encoding='utf-8')
    start = source.index("    {\n        const row = document.createElement('div');")
    switch_code = source[start:source.index('    const btnArea', start)]
    save_code = source[source.index('async function saveCatgirlFromPanel('):
                       source.index('async function ensureCanModifyCardsOutsideVoiceMode(')]
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            page.route('**/*', lambda route: route.abort())
            page.set_content('<div id="editor"></div>')
            page.evaluate("""({enabled, backupBusy, code}) => {
                window.savedChoice = !enabled;
                window.saveEvents = [];
                window.warnings = [];
                window.showAlertDialog = async (text, options) => warnings.push([text, options.type]);
                window.t = key => key;
                window.setInterval = () => 1;
                window.showMessage = () => {};
                window.fetch = async (path, init) => {
                    if (path === '/api/chat-sync/status') {
                        const snapshot = savedChoice;
                        saveEvents.push(['readChoice', snapshot]);
                        return {ok: true, json: async () => ({characters: [{displayName: 'Synthetic',
                            characterSyncId: 'a'.repeat(32), syncEnabled: snapshot}]})};
                    }
                    if (path.endsWith('/sync-choice')) {
                        savedChoice = JSON.parse(init.body).enabled;
                        saveEvents.push(['saveChoice', savedChoice]);
                        return {ok: true, json: async () => ({})};
                    }
                    if (path === '/api/characters/catgirl/Synthetic') {
                        saveEvents.push(['saveCard']);
                        return {ok: true, json: async () => ({success: true, recovery_backup_cleanup_failed: backupBusy})};
                    }
                    throw new Error('Unexpected fixture API: ' + path);
                };
                window.ensureSafeExistingCharacterPathName = async () => true;
                window.collectCharacterFields = () => ({data: {'档案名': 'Synthetic'}, fieldOrder: []});
                window.attachCharacterFieldOrderPayload = () => {};
                window.buildLocalCatgirlRawData = (_name, data) => data;
                window.syncCharacterCardCache = () => {};
                window.setLocalRawDataFieldOrder = () => {};
                window.mergeFreshCatgirlRawDataWithLocal = (_fresh, local) => local;
                window.loadCharacterData = async () => ({'猫娘': {Synthetic: {}}});
                window.loadCharacterCards = async () => {};
                window.buildCatgirlDetailForm = (name, _data, isNew, container) => {
                    const form = document.createElement('form');
                    form.innerHTML = '<input name="档案名" value="Synthetic" readonly>';
                    container.replaceChildren(form);
                    new Function('form', 'isNew', 'name', code)(form, isNew, name);
                };
            }""", {'enabled': enabled, 'backupBusy': backup_busy, 'code': switch_code})
            _install_profile_sync(page)
            page.add_script_tag(content=save_code)
            result = page.evaluate("""async enabled => {
                buildCatgirlDetailForm('Synthetic', {}, false, document.getElementById('editor'));
                const original = document.querySelector('form');
                await original._chatSyncLoadPromise;
                original.querySelector('[name="chat_sync_enabled"]').checked = enabled;
                saveEvents.length = 0;
                const saved = await saveCatgirlFromPanel(original, 'Synthetic', false);
                const rebuilt = document.querySelector('form');
                await rebuilt._chatSyncLoadPromise;
                return {saved, persisted: savedChoice, checked: rebuilt.querySelector('[role="switch"]').checked,
                    rebuilt: rebuilt !== original, events: saveEvents};
            }""", enabled)
            assert result['saved'] and result['rebuilt']
            assert result['persisted'] == enabled
            assert result['checked'] == enabled, result['events']
            assert page.evaluate("window.warnings") == (
                [['memory.recoveryBackupCleanupFailed', 'warning']] if backup_busy else []
            )
        finally:
            browser.close()


def test_card_choice_uses_effective_pending_consent_while_binding_is_still_paused():
    """A durable resume choice is visible before an offline binding can activate."""
    run_script(r"""(async()=>{
        response=()=>({characters:[{displayName:'Synthetic',characterSyncId:uid,
            syncEnabled:true,syncPending:true,binding:{enabled:false,bindingId:'binding',generation:2}}]});
        assert.equal(await window.nekoCharacterProfileSync.getSyncChoice('Synthetic'),true);
    })().catch(e=>{console.error(e);process.exitCode=1;});
    """)


def test_card_choice_reads_only_the_effective_choice_never_the_binding_flag():
    """A saved Off stays off even while a first grant's binding is still enabled."""
    run_script(r"""(async()=>{
        response=()=>({characters:[{displayName:'Synthetic',characterSyncId:uid,
            syncEnabled:false,syncPending:false,binding:{enabled:true,bindingId:null,generation:1}}]});
        assert.equal(await window.nekoCharacterProfileSync.getSyncChoice('Synthetic'),false);
    })().catch(e=>{console.error(e);process.exitCode=1;});
    """)


def test_sync_navigation_copy_uses_saved_card_settings_instead_of_retired_actions():
    """Setup and binding retries use the card switch, not the recovery-only panel."""
    for language in ('en', 'es', 'ja', 'ko', 'pt', 'ru', 'zh-CN', 'zh-TW'):
        locale = json.loads((ROOT / 'static/locales' / (language + '.json')).read_text(encoding="utf-8"))['chatSync']
        for key in ('setupNeedsSave', 'profileNeedsBinding'):
            assert locale['moreOptions'].casefold() not in locale[key].casefold(), (language, key)



def test_retryable_setup_diagnostic_never_requests_resaving_the_card():
    run_script(r"""(async()=>{
        const messages=[];
        window.showMessage=(text,kind)=>messages.push({text,kind});
        window.nekoChatSync={describeError:error=>'reason:'+error};
        response=()=>({characters:[{displayName:'Synthetic',characterSyncId:uid,
            syncSetupDiagnostic:'chat_sync_login_required'}]});
        await window.nekoCharacterProfileSync.poll();
        await window.nekoCharacterProfileSync.poll();
        assert.deepEqual(messages,[{text:'reason:chat_sync_login_required',kind:'warning'}]);
        assert(!messages[0].text.includes('setupNeedsSave'));
    })().catch(e=>{console.error(e);process.exitCode=1;});
    """)


@pytest.fixture
def card_assist_form():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            page.route('**/*', lambda route: route.abort())
            page.set_content('<input id="content-folder" hidden><input id="preview-image" hidden>'
                             '<form id="synthetic-card"><textarea name="Personality">Quiet</textarea>'
                             '<div class="add-field-area"></div></form>')
            for script in ('reserved_fields_utils.js', 'character_card_manager/core-and-upload.js',
                           'character_card_manager/card-companion.js', 'character_card_manager/master-profile.js'):
                page.add_script_tag(path=str(ROOT / 'static/js' / script))
            source = (ROOT / 'static/js/character_card_manager/card-form-and-actions.js').read_text(encoding='utf-8')
            start = source.index("    {\n        const row = document.createElement('div');")
            page.evaluate("""code => {
                window.t = key => key;
                const form = document.querySelector('form');
                new Function('form', 'isNew', 'name', code)(form, true, 'Synthetic');
            }""", source[start:source.index('    const btnArea', start)])
            yield page
        finally:
            browser.close()


@pytest.mark.parametrize('backup_busy', [False, True])
def test_card_save_feedback_precedes_list_refresh_and_does_not_block_cache_update(card_assist_form, backup_busy):
    page = card_assist_form
    for script in ('character-data-and-transfer.js', 'card-form-and-actions.js'):
        page.add_script_tag(path=str(ROOT / 'static/js/character_card_manager' / script))
    page.evaluate("""backupBusy => {
        const form = document.querySelector('form');
        form.insertAdjacentHTML('afterbegin', '<input name="档案名" value="Synthetic" readonly>');
        window.messages = [];
        window.showMessage = (text, type) => messages.push([text, type]);
        window.fetch = async () => ({ok: true, json: async () => ({
            success: true, recovery_backup_cleanup_failed: backupBusy
        })});
        window.renderCharaCardsView = () => {};
        window.buildCatgirlDetailForm = () => {};
        window.loadCharacterData = async () => ({'猫娘': {Synthetic: {}}});
        window.loadCharacterCards = async () => {
            window.warningAtRefresh = document.querySelector('.ccm-modal-desc')?.textContent ?? null;
            await new Promise(resolve => { window.finishRefresh = resolve; });
            window.characterCards = [];
        };
        saveCatgirlFromPanel(form, 'Synthetic', false).then(saved => { window.saved = saved; });
    }""", backup_busy)
    page.wait_for_function("typeof window.finishRefresh === 'function'", timeout=2000)
    assert page.evaluate("window.warningAtRefresh") == ('memory.recoveryBackupCleanupFailed' if backup_busy else None)
    assert page.evaluate("window.messages") == ([] if backup_busy else [['character.saveSuccess', 'success']])
    page.evaluate("finishRefresh()")
    page.wait_for_function("window.saved !== undefined", timeout=2000)
    assert page.evaluate("window.saved") is True
    assert page.evaluate("characterCards[0].rawData.Personality") == 'Quiet'
    assert page.evaluate("characterCards[0].rawData._reserved.field_order") == ['Personality']
    assert page.locator('.ccm-modal-overlay').count() == int(backup_busy)


@pytest.mark.parametrize('enabled', [False, True])
def test_card_assist_generation_cannot_read_or_change_sync_choice(card_assist_form, enabled):
    result = card_assist_form.evaluate(r"""async enabled => {
        const form = document.querySelector('form');
        const toggle = form.querySelector('[role="switch"]');
        const defaultChecked = toggle.checked;
        toggle.checked = enabled;
        const requests = [], messages = [];
        window._companionSetBusy = () => {};
        window._companionAppendTyping = () => ({remove() {}});
        window._companionEnsureLiveForm = state => state.form.isConnected;
        window._cardAssistFetch = async (path, body) => {
            requests.push({path, body});
            return {fields: {Personality: 'Friendly', chat_sync_enabled: true}};
        };
        window._cardAssistFlashRow = () => {};
        window._companionRefreshFormSnapshot = () => {};
        window._companionTryAutoSave = async () => {};
        window._companionAppendAssistant = (_state, text) => messages.push(text);
        window._companionAppendError = (_state, error) => {throw error;};
        window._companionUpdateQuickAvailability = () => {};
        const state = {form, isNew: true, originalName: '', description: 'Synthetic character',
            collectedAnswers: {}, chatHistory: []};
        await _companionRunGenerate(state);
        // Chat/refine actions share the final form application boundary.
        _cardAssistApplyToForm(form, {chat_sync_enabled: true}, ['chat_sync_enabled'], '', true);
        return {defaultChecked, checked: toggle.checked, requests,
            leakedFields: form.querySelectorAll('textarea[name="chat_sync_enabled"]').length,
            personality: form.querySelector('textarea[name="Personality"]').value,
            assistantContext: JSON.stringify(state.chatHistory), messages: messages.join('\n')};
    }""", enabled)
    assert result['defaultChecked'] is False
    assert result['requests'][0]['body']['target_field_keys'] == ['Personality']
    assert result['requests'][0]['body']['current_card'] == {'Personality': 'Quiet'}
    assert result['checked'] is enabled
    assert result['leakedFields'] == 0
    assert result['personality'] == 'Friendly'
    assert 'chat_sync_enabled' not in result['assistantContext']
    assert 'chat_sync_enabled' not in result['messages']


@pytest.mark.parametrize('enabled', [False, True])
def test_card_field_autosave_excludes_sync_control(card_assist_form, enabled):
    card_assist_form.add_script_tag(path=str(ROOT / 'static/js/character_card_manager/card-form-and-actions.js'))
    result = card_assist_form.evaluate("""async enabled => {
        const form = document.querySelector('form');
        const toggle = form.querySelector('[role="switch"]');
        toggle.checked = enabled;
        const calls = [];
        window.fetch = async (path, init) => {
            calls.push({path, body: JSON.parse(init.body)});
            return {ok: false};
        };
        await panelAutoSaveCatgirlField(form.querySelector('textarea'), 'Synthetic');
        const callsAfterTextSave = calls.length;
        await panelAutoSaveCatgirlField(toggle, 'Synthetic');
        return {calls, callsAfterTextSave, checked: toggle.checked};
    }""", enabled)
    assert result['callsAfterTextSave'] == 1
    assert len(result['calls']) == 1
    assert result['calls'][0]['body']['Personality'] == 'Quiet'
    assert 'chat_sync_enabled' not in result['calls'][0]['body']
    assert result['checked'] is enabled


def test_manager_dialog_removes_its_keydown_listener_on_every_close(card_assist_form):
    page = card_assist_form
    page.add_script_tag(path=str(ROOT / 'static/js/character_card_manager/character-data-and-transfer.js'))
    page.add_style_tag(path=str(ROOT / 'static/css/character_card_manager.css'))
    page.evaluate("""() => {
        window.keyHandlers = new Set();
        const add = document.addEventListener.bind(document);
        const remove = document.removeEventListener.bind(document);
        document.addEventListener = (name, fn, options) => {
            if (name === 'keydown') keyHandlers.add(fn);
            add(name, fn, options);
        };
        document.removeEventListener = (name, fn, options) => {
            if (name === 'keydown') keyHandlers.delete(fn);
            remove(name, fn, options);
        };
    }""")
    for action, expected in [('ok', True), ('overlay', None), ('escape', None), ('cancel', False)]:
        page.evaluate("""action => {
            window.answer = 'pending';
            const dialog = action === 'cancel' ? showConfirmDialog('Continue?') : showAlertDialog('Warning');
            dialog.then(result => { window.answer = result; });
        }""", action)
        assert page.evaluate("keyHandlers.size") == 1
        overlay = page.locator('.ccm-modal-overlay')
        if action == 'escape':
            page.keyboard.press('Escape')
        elif action == 'overlay':
            overlay.click(position={'x': 2, 'y': 2})
        else:
            overlay.get_by_role('button', name=f'common.{action}', exact=True).click()
        assert overlay.count() == 0
        assert page.evaluate("window.answer") == expected
        assert page.evaluate("keyHandlers.size") == 0, action


@pytest.mark.parametrize("order", ["preview_first", "delete_first", "other_selected", "delete_failed"])
def test_cloud_delete_with_pending_preview(order):
    run_script(r"""
        (async()=>{
            const order=ORDER, other='b'.repeat(32), tick=()=>new Promise(resolve=>setImmediate(resolve));
            let resolvePreview, finishDelete, rejectDelete, reads=0;
            response=(path,init)=>{
                if(path.endsWith('/characters'))return {characters:[
                    {characterSyncId:uid,displayName:'First'}, {characterSyncId:other,displayName:'Other'}]};
                if(init?.method==='DELETE')return new Promise((resolve,reject)=>{finishDelete=resolve;rejectDelete=reject;});
                if(path.endsWith(other+'/profile'))return {profile:null};
                if(path.endsWith(uid+'/profile') && ++reads===2)return new Promise(resolve=>resolvePreview=resolve);
                return {profile,revision:3,profileHash:'e'.repeat(64)};
            };
            await window.nekoCharacterProfileSync.cloudImport();
            const panel=body.children[0], choose=button(panel,'First');
            const del=()=>flatten(panel).find(n=>n.dataset.cloudAction==='delete');
            const create=()=>button(panel,'chatSync.cloudCreate');
            await choose.events.click();
            const next=choose.events.click();await tick();
            const deleting=del().events.click();await tick();
            const prompt=body.children.find(n=>n.id==='character-profile-sync-prompt');
            await button(prompt,'chatSync.cloudDeleteConfirmAction').events.click();await tick();
            if(order==='preview_first'||order==='delete_failed'){
                resolvePreview({profile});await next;
                assert(del().disabled && create().disabled && choose.disabled);
                await create().events.click();await del().events.click();
                assert(!calls.some(c=>c.path.endsWith('/import')));
            }
            if(order==='delete_failed'){
                rejectDelete(new Error('failed'));await deleting;
                assert(!del().disabled && !create().disabled && !choose.disabled);
                return;
            }
            if(order==='other_selected')await button(panel,'Other').events.click();
            finishDelete({deleted:true});await deleting;
            if(order!=='preview_first'){resolvePreview({profile});await next;}
            assert(!button(panel,'First'));
            assert.equal(calls.filter(c=>c.init?.method==='DELETE').length,1);
            if(order==='other_selected'){
                assert(del() && !del().disabled && !create());
                assert(flatten(panel).some(n=>n.textContent==='chatSync.cloudProfileEmpty'));
            }else assert(!panel.querySelector('[data-profile-preview]'));
        })().catch(e=>{console.error(e);process.exitCode=1;});
    """.replace("ORDER", json.dumps(order)))


def test_cloud_role_delete_requires_second_confirmation_and_removes_role_on_success():
    """Deleting a cloud role requires explicit confirmation and removes the deleted item from the dialog."""
    run_script(r"""
        (async()=>{
            const deletedUid='b'.repeat(32);
            response=(path,init)=>{
                if(path.endsWith('/cloud/characters'))return{characters:[
                    {characterSyncId:uid,displayName:'Bound Role',boundLocally:true,locallyDeleted:false},
                    {characterSyncId:deletedUid,displayName:'Orphan Role',boundLocally:false,locallyDeleted:true},
                ]};
                if(path.endsWith('/profile'))return{profile:null,revision:0,profileHash:null};
                if(init&&init.method==='DELETE'&&path==='/api/chat-sync/cloud/characters/'+deletedUid){
                    return{characterSyncId:deletedUid,deleted:true};
                }
                throw new Error('Unexpected API: '+path);
            };
            await window.nekoCharacterProfileSync.cloudImport();
            const panel=body.children[0];
            assert.equal(calls.length,1);

            // Bound role disables delete button and shows bound hint.
            await button(panel,'Bound Role').events.click();
            const boundDel=flatten(panel).find(n=>n.dataset.cloudAction==='delete');
            assert(boundDel&&boundDel.disabled===true);
            assert(flatten(panel).some(n=>n.textContent==='chatSync.cloudDeleteBoundForbidden'));

            // Locally deleted role uses locallyDeleted label and allows deleting even with empty profile.
            const orphanBtn=button(panel,'chatSync.cloudRoleLocallyDeleted');
            assert(orphanBtn);
            await orphanBtn.events.click();
            assert(flatten(panel).some(n=>n.textContent==='chatSync.cloudLocallyDeletedHint'));
            assert(flatten(panel).some(n=>n.textContent==='chatSync.cloudProfileEmpty'));
            const orphanDel=flatten(panel).find(n=>n.dataset.cloudAction==='delete');
            assert(orphanDel&&!orphanDel.disabled);

            // Cancelling second confirmation sends no DELETE request.
            const cancelAttempt=orphanDel.events.click();
            await new Promise(resolve=>setImmediate(resolve));
            const promptCancel=body.children.find(n=>n.id==='character-profile-sync-prompt');
            assert(promptCancel&&promptCancel.open);
            await button(promptCancel,'common.cancel').events.click();
            await cancelAttempt;
            assert(!calls.some(c=>c.init&&c.init.method==='DELETE'));

            // Confirming second confirmation sends DELETE and removes button & preview.
            const confirmAttempt=orphanDel.events.click();
            await new Promise(resolve=>setImmediate(resolve));
            const promptConfirm=body.children.find(n=>n.id==='character-profile-sync-prompt');
            assert(promptConfirm&&promptConfirm.open);
            await button(promptConfirm,'chatSync.cloudDeleteConfirmAction').events.click();
            await confirmAttempt;
            const delCalls=calls.filter(c=>c.init&&c.init.method==='DELETE');
            assert.equal(delCalls.length,1);
            assert.equal(delCalls[0].path,'/api/chat-sync/cloud/characters/'+deletedUid);
            assert(!flatten(panel).includes(orphanBtn));
            assert(!panel.querySelector('[data-profile-preview]'));
            assert(flatten(panel).some(n=>n.textContent==='chatSync.cloudDeleted'));
        })().catch(e=>{console.error(e);process.exitCode=1;});
    """)


@pytest.mark.parametrize("theme,width", [("light", 1280), ("dark", 375)])
def test_cloud_delete_browser_flow_in_light_and_dark_themes(theme, width):
    """Real browser verification of cloud role delete preview, 2nd confirmation, and removal."""
    from playwright.sync_api import sync_playwright

    labels = json.loads((ROOT / "static/locales/zh-CN.json").read_text(encoding="utf-8"))
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": width, "height": 700})
            page.route("**/*", lambda route: route.abort())
            page.set_content(f'<html data-theme="{theme}"><body></body></html>')
            page.add_style_tag(path=str(ROOT / "static/css/chat_sync.css"))
            page.add_style_tag(path=str(ROOT / "static/css/neko-ui.css"))
            page.evaluate("""labels => {
                window.deletedRequests = [];
                window.t = (key, values) => {
                    const [ns, name] = key.split('.');
                    let text = (labels[ns] && labels[ns][name]) || key;
                    if (values) {
                        for (const [k, v] of Object.entries(values)) {
                            text = text.replaceAll('{{' + k + '}}', String(v));
                        }
                    }
                    return text;
                };
                const orphanUid = 'b'.repeat(32);
                const profile = {schemaVersion: 1, name: 'OrphanCat', nickname: 'Cat', systemPrompt: 'Prompt', fields: [], persona: null};
                window.fetch = async (path, init) => {
                    if (path === '/api/chat-sync/cloud/characters') {
                        return {ok: true, json: async () => ({characters: [
                            {characterSyncId: orphanUid, displayName: 'OrphanCat', boundLocally: false, locallyDeleted: true},
                        ]})};
                    }
                    if (path === '/api/chat-sync/cloud/characters/' + orphanUid + '/profile') {
                        return {ok: true, json: async () => ({profile, revision: 1, profileHash: 'a'.repeat(64)})};
                    }
                    if (init && init.method === 'DELETE' && path === '/api/chat-sync/cloud/characters/' + orphanUid) {
                        window.deletedRequests.push(path);
                        return {ok: true, json: async () => ({characterSyncId: orphanUid, deleted: true})};
                    }
                    return {ok: false, json: async () => ({detail: 'unexpected'})};
                };
            }""", labels)
            _install_profile_sync(page)
            page.evaluate("window.nekoCharacterProfileSync.cloudImport()")
            modal = page.locator("#character-profile-sync-dialog")
            modal.wait_for(state="visible")
            role_btn = modal.locator(".chat-sync-role-list button")
            assert role_btn.count() == 1
            assert "本机已删除" in role_btn.inner_text()
            role_btn.click()
            del_btn = modal.locator('[data-cloud-action="delete"]')
            del_btn.wait_for(state="visible")
            bounds = modal.bounding_box()
            assert bounds["x"] >= 0 and bounds["x"] + bounds["width"] <= width + 1
            # Click delete -> second confirmation prompt appears above modal.
            del_btn.click()
            prompt = page.locator("#character-profile-sync-prompt")
            prompt.wait_for(state="visible")
            assert "一并删除本机上的这个角色" in prompt.inner_text()
            prompt.get_by_role("button", name=labels["chatSync"]["cloudDeleteConfirmAction"], exact=True).click()
            prompt.wait_for(state="detached")
            page.wait_for_function("window.deletedRequests.length === 1")
            assert modal.locator(".chat-sync-role-list button").count() == 0
            assert modal.locator("[data-profile-preview]").count() == 0
            assert "已从云端永久删除" in modal.get_by_role("status").inner_text()
        finally:
            browser.close()


def test_cloud_import_offers_installation_and_role_recovery_when_quarantined():
    """Quarantined cloud list and pending-role import both offer direct recovery inside cloudImport."""
    run_script(r"""
        (async()=>{
            let quarantined=true, rolePending=true, refreshedCards=0;
            window.loadCharacterCards=async()=>{refreshedCards++;};
            global.fetch=async(path,init)=>{
                calls.push({path,init});
                if(path==='/api/chat-sync/cloud/characters'){
                    if(quarantined)return{ok:false,json:async()=>({detail:'chat_sync_writer_recovery_required'})};
                    return{ok:true,json:async()=>({characters:[
                        {characterSyncId:uid,displayName:'CloudCat',boundLocally:false,locallyDeleted:true},
                    ]})};
                }
                if(path==='/api/chat-sync/recovery/preview'){
                    assert.equal(init.method,'POST');
                    assert.equal(init.body,undefined);
                    quarantined=false;
                    return{ok:true,json:async()=>({deletions:{count:0}})};
                }
                if(path==='/api/chat-sync/cloud/characters/'+uid+'/profile'){
                    return{ok:true,json:async()=>({profile,revision:2,profileHash:'f'.repeat(64)})};
                }
                if(path==='/api/chat-sync/cloud/characters/'+uid+'/import'){
                    if(rolePending)return{ok:false,json:async()=>({detail:'chat_sync_writer_recovery_required'})};
                    return{ok:true,json:async()=>({characterSyncId:uid,displayName:'CloudCat',existing:false,enabled:true})};
                }
                if(path==='/api/chat-sync/status'){
                    return{ok:true,json:async()=>({writerRecoveryRequired:false,characters:[
                        {displayName:'CloudCat',characterSyncId:uid,binding:{writerRecoveryRequired:rolePending}},
                    ]})};
                }
                if(path==='/api/chat-sync/characters/'+uid+'/recovery/preview'){
                    assert.equal(init.method,'POST');
                    assert.equal(init.body,undefined);
                    rolePending=false;
                    return{ok:true,json:async()=>({deletions:{count:0}})};
                }
                throw new Error('Unexpected path: '+path);
            };
            await window.nekoCharacterProfileSync.cloudImport();
            const panel=body.children[0];
            assert(flatten(panel).some(n=>n.textContent==='chatSync.writerRecoveryRequired'));
            const installRecover=flatten(panel).find(n=>n.dataset.syncAction==='recover');
            assert(installRecover && installRecover.textContent==='chatSync.recoverWriter');

            // Clicking recover runs installation recovery and reloads the cloud character list.
            await installRecover.events.click();
            assert(!flatten(panel).some(n=>n.dataset.syncAction==='recover'));
            const roleBtn=button(panel,'chatSync.cloudRoleLocallyDeleted');
            assert(roleBtn);

            // Clicking import when the role still has pending recovery evidence refreshes cards
            // and offers per-role recovery directly.
            await roleBtn.events.click();
            await button(panel,'chatSync.cloudCreate').events.click();
            assert.equal(refreshedCards,1);
            const roleRecover=flatten(panel).find(n=>n.dataset.syncAction==='recover');
            assert(roleRecover);
            await roleRecover.events.click();
            assert(calls.some(c=>c.path==='/api/chat-sync/characters/'+uid+'/recovery/preview'));
            assert(button(panel,'chatSync.cloudRoleLocallyDeleted'));
        })().catch(e=>{console.error(e);process.exitCode=1;});
    """)


def test_cloud_import_refreshes_cards_after_close_and_skips_stale_role_recovery():
    """Closing cloudImport mid-import still refreshes cards, and stale errors never trigger per-role recovery."""
    run_script(r"""
        (async()=>{
            // 1) Closing the dialog while POST /import is in flight still calls loadCharacterCards() on success.
            let resolveImport, refreshedCards=0;
            window.loadCharacterCards=async()=>{refreshedCards++;};
            global.fetch=async(path,init)=>{
                calls.push({path,init});
                if(path==='/api/chat-sync/cloud/characters'){
                    return{ok:true,json:async()=>({characters:[
                        {characterSyncId:uid,displayName:'CloudCat',boundLocally:false,locallyDeleted:false},
                    ]})};
                }
                if(path==='/api/chat-sync/cloud/characters/'+uid+'/profile'){
                    return{ok:true,json:async()=>({profile,revision:2,profileHash:'f'.repeat(64)})};
                }
                if(path==='/api/chat-sync/cloud/characters/'+uid+'/import'){
                    return new Promise(r=>{resolveImport=r;});
                }
                throw new Error('Unexpected path: '+path);
            };
            await window.nekoCharacterProfileSync.cloudImport();
            const panel1=body.children[0];
            await button(panel1,'CloudCat').events.click();
            const importPromise=button(panel1,'chatSync.cloudCreate').events.click();
            await Promise.resolve();
            panel1.close();
            resolveImport({ok:true,json:async()=>({characterSyncId:uid,displayName:'CloudCat',existing:false,enabled:true})});
            await importPromise;
            assert.equal(refreshedCards,1);

            // 2) If /import hits a stale installation-quarantine error (already recovered elsewhere)
            //    and the existing paused local role has binding.writerRecoveryRequired === false,
            //    cloudImport must NOT offer or invoke per-role recovery (which would re-enable it).
            calls.length=0;
            let importErrOnce=true, rolePending=false;
            global.fetch=async(path,init)=>{
                calls.push({path,init});
                if(path==='/api/chat-sync/cloud/characters'){
                    return{ok:true,json:async()=>({characters:[
                        {characterSyncId:uid,displayName:'CloudCat',boundLocally:true,locallyDeleted:false},
                    ]})};
                }
                if(path==='/api/chat-sync/cloud/characters/'+uid+'/profile'){
                    return{ok:true,json:async()=>({profile,revision:2,profileHash:'f'.repeat(64)})};
                }
                if(path==='/api/chat-sync/cloud/characters/'+uid+'/import'){
                    if(importErrOnce){
                        importErrOnce=false;
                        return{ok:false,json:async()=>({detail:'chat_sync_writer_recovery_required'})};
                    }
                    return{ok:false,json:async()=>({detail:'chat_sync_writer_recovery_required'})};
                }
                if(path==='/api/chat-sync/status'){
                    return{ok:true,json:async()=>({writerRecoveryRequired:false,characters:[
                        {displayName:'CloudCat',characterSyncId:uid,binding:{generation:2,writerRecoveryRequired:rolePending}},
                    ]})};
                }
                if(path==='/api/chat-sync/characters/'+uid+'/recovery/preview'){
                    throw new Error('Must not call per-role recovery when role is not pending');
                }
                throw new Error('Unexpected path: '+path);
            };
            await window.nekoCharacterProfileSync.cloudImport();
            const panel2=body.children[0];
            await button(panel2,'CloudCat').events.click();
            await button(panel2,'chatSync.cloudCreate').events.click();
            assert(!flatten(panel2).some(n=>n.dataset.syncAction==='recover'));
            assert(!calls.some(c=>c.path==='/api/chat-sync/characters/'+uid+'/recovery/preview'));
            assert.equal(refreshedCards,2);
            assert(button(panel2,'CloudCat'));

            // 3) If rolePending was true when the button appeared, but cleared before clicking Recover,
            //    clicking Recover re-checks /status and skips POST /characters/{uid}/recovery/preview.
            rolePending=true;
            await button(panel2,'CloudCat').events.click();
            await button(panel2,'chatSync.cloudCreate').events.click();
            const recoverBtn=flatten(panel2).find(n=>n.dataset.syncAction==='recover');
            assert(recoverBtn);
            rolePending=false;
            await recoverBtn.events.click();
            assert(!calls.some(c=>c.path==='/api/chat-sync/characters/'+uid+'/recovery/preview'));
            assert(!flatten(panel2).some(n=>n.dataset.syncAction==='recover'));
            assert(button(panel2,'CloudCat'));
            panel2.close();
        })().catch(e=>{console.error(e);process.exitCode=1;});
    """)


@pytest.mark.parametrize("theme,width", [("light", 1280), ("dark", 375)])
def test_cloud_import_installation_recovery_browser_flow(theme, width):
    """Real Chromium verification of quarantined cloudImport recovery in light/dark themes."""
    from playwright.sync_api import sync_playwright

    labels = json.loads((ROOT / "static/locales/zh-CN.json").read_text(encoding="utf-8"))
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": width, "height": 700})
            page.route("**/*", lambda route: route.abort())
            page.set_content(f'<html data-theme="{theme}"><body></body></html>')
            page.add_style_tag(path=str(ROOT / "static/css/chat_sync.css"))
            page.add_style_tag(path=str(ROOT / "static/css/neko-ui.css"))
            page.evaluate("""labels => {
                window.quarantined = true;
                window.recoveryCalls = [];
                window.t = (key, values) => {
                    const [ns, name] = key.split('.');
                    let text = (labels[ns] && labels[ns][name]) || key;
                    if (values) {
                        for (const [k, v] of Object.entries(values)) {
                            text = text.replaceAll('{{' + k + '}}', String(v));
                        }
                    }
                    return text;
                };
                window.fetch = async (path, init) => {
                    if (path === '/api/chat-sync/cloud/characters') {
                        if (window.quarantined) {
                            return {ok: false, json: async () => ({detail: 'chat_sync_writer_recovery_required'})};
                        }
                        return {ok: true, json: async () => ({characters: [
                            {characterSyncId: 'b'.repeat(32), displayName: 'RecoveredCat', boundLocally: false, locallyDeleted: true},
                        ]})};
                    }
                    if (path === '/api/chat-sync/recovery/preview' && init && init.method === 'POST') {
                        window.recoveryCalls.push(path);
                        window.quarantined = false;
                        return {ok: true, json: async () => ({deletions: {count: 0}})};
                    }
                    return {ok: false, json: async () => ({detail: 'unexpected'})};
                };
            }""", labels)
            _install_profile_sync(page)
            page.evaluate("window.nekoCharacterProfileSync.cloudImport()")
            modal = page.locator("#character-profile-sync-dialog")
            modal.wait_for(state="visible")
            recover_btn = modal.locator('[data-sync-action="recover"]')
            recover_btn.wait_for(state="visible")
            bounds = modal.bounding_box()
            assert bounds["x"] >= 0 and bounds["x"] + bounds["width"] <= width + 1
            assert labels["chatSync"]["writerRecoveryRequired"] in modal.get_by_role("status").inner_text()
            recover_btn.click()
            page.wait_for_function("window.recoveryCalls.length === 1")
            modal.locator(".chat-sync-role-list button").wait_for(state="visible")
            assert modal.locator('[data-sync-action="recover"]').count() == 0
            assert "RecoveredCat" in modal.locator(".chat-sync-role-list button").inner_text()
        finally:
            browser.close()
