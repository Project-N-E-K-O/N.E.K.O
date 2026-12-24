"""Sync controls stay independent of the capsule chat history display."""

import json
import os
import re
from pathlib import Path

import pytest

from tests.chat_styles import read_chat_styles
from tests.helpers.flat_domain_source import flat_domain_source
from tests.node_harness import run_node_script
from tests.static_app_parts import resolve_migrated_part_path
from tests.support.websocket_source_harness import _block_after, read_websocket_js, read_websocket_source
from tests.support.shell_template import expand_init_domains


ROOT = Path(__file__).resolve().parents[2]
DOMAIN_HELPER = ROOT / "tests/helpers/flat-domain-source.cjs"


def _install_chat_sync(page, domain: str = "app-chat-sync") -> None:
    """Unit shards can run without a prebuilt frontend. Compile the registered leaf in Node."""
    page.add_script_tag(content=flat_domain_source(f"static/app/{domain}.js"))


def run_script(assertions: str) -> None:
    """Run the actual served JavaScript with isolated DOM/host boundaries."""
    bootstrap = r"""
        const fs = require('node:fs');
        const vm = require('node:vm');
        const assert = require('node:assert/strict');
        // Like a real document, a load event with no registered listener does nothing.
        const documentEvents = {DOMContentLoaded(){}}, windowEvents = {}, intervals = [], dispatchedEvents = [], clearedIntervals=[];
        function element() {
            return {children:[],events:{},dataset:{},open:false, setAttribute(){},
                appendChild(child){this.children.push(child);child.remove=()=>{this.children=this.children.filter(item=>item!==child);};},
                addEventListener(name,callback){this.events[name]=callback;},
                replaceChildren(){this.children=[];},
                querySelectorAll(selector){const all=this.children.flatMap(child=>[child,...child.querySelectorAll('*')]);
                    if(selector==='*')return all;
                    return all.filter(child=>selector==='[data-sync-action]'?!!child.dataset.syncAction:
                        selector==='[data-history-action]'?!!child.dataset.historyAction:
                        selector.includes('"'+(child.dataset.syncAction||child.dataset.historyAction)+'"'));},
                querySelector(selector){return this.querySelectorAll(selector)[0];},
                showModal(){this.open=true;},close(){this.open=false;if(this.events.close)this.events.close();}};
        }
        const headerButton=element(), body=element();
        global.window = { addEventListener(name,callback) {windowEvents[name]=callback;}, dispatchEvent(event){dispatchedEvents.push(event);return true;}, confirm(){return true;},
            setInterval(callback,delay){intervals.push({callback,delay});return intervals.length;},clearInterval(id){clearedIntervals.push(id);},
            lanlan_config: { lanlan_name: 'Neko' }, t(key,values) { return values && values.name ? key+':'+values.name
                :values && typeof values.count==='number'?key+':'+values.count:key; } };
        global.document = { addEventListener(name,callback) {documentEvents[name]=callback;},
            getElementById(){return headerButton;},createElement:element,body,
            dispatchEvent(event){if(documentEvents[event.type])documentEvents[event.type](event);} };
        global.fetch = () => { throw new Error('Unexpected chat-history request'); };
        vm.runInThisContext(require(process.argv[1]).flatDomainScript('static/app/app-chat-sync.js'));
        const id = 'a'.repeat(32), other = 'b'.repeat(32);
        const original = {messageId:id,characterSyncId:'c'.repeat(32),role:'user',text:'same',
            originalTime:'1791540000123',originStreamId:'d'.repeat(32),originSeq:1};
    """
    script = (bootstrap + assertions).replace('process.argv[1]', json.dumps(str(DOMAIN_HELPER)))
    # The script only simulates in memory, so a runner stall after it started may run it once more.
    result = run_node_script("node", script, rerun_safe=True, capture_output=True, timeout=10)
    assert result.returncode == 0, result.stderr


def test_media_extension_does_not_restore_or_reorder_capsule_history():
    run_script(r"""(async()=>{
        const messages=[{id:'live',role:'user',blocks:[{type:'image',url:'local-image'}]}];
        window.reactChatWindowHost={getState:()=>({messages}),setMessages(){throw new Error('No archive injection');}};
        await window.nekoChatSync.notifyMediaChanged();
        assert.equal(window.nekoChatSync.mergeHistory,undefined);
        assert.equal(messages[0].blocks[0].url,'local-image');
    })().catch(error=>{console.error(error);process.exitCode=1;});
    """)


@pytest.mark.parametrize('failure', ['configuration', 'not_ready', 'receipt', 'none'])
@pytest.mark.parametrize('restoration', ['success', 'silent_failure', 'exception', 'role_changed'])
def test_cloud_model_failure_is_visible_after_restoration_without_false_admission(failure, restoration):
    run_script(r"""(async()=>{
        const failure=FAILURE,restoration=RESTORATION,reloads=[],receipts=[],toasts=[];
        const candidate={token:'candidate-token',path:'/user_live2d/candidate/model.model3.json',name:'Neko'};
        window.live2dManager={currentModel:{},getCurrentModel(){return this.currentModel;}};
        window.showStatusToast=(...args)=>toasts.push(args);
        window.handleModelReload=async(name,options)=>{
            reloads.push({name,options});
            if(options.temporaryConfig){
                assert.equal(options.preservePreviousUntilLoaded,true);
                assert.equal(options.throwOnError,true);
                if(failure==='configuration'){
                    window.live2dManager.currentModel=null;
                    throw new Error('private provider details');
                }
                window.live2dManager._lastLoadedModelPath=candidate.path;
                window.live2dManager._modelLoadState=failure==='not_ready'?'idle':'ready';
                return true;
            }
            if(restoration==='role_changed')window.lanlan_config.lanlan_name='Other';
            if(restoration==='exception')throw new Error('private restoration details');
            return restoration==='silent_failure'?undefined:true;
        };
        global.fetch=async(path,options)=>({ok:true,json:async()=>{
            if(path.endsWith('/status'))return{characters:[{displayName:'Neko',characterSyncId:original.characterSyncId}]};
            if(path.endsWith('/model-sync'))return{candidate};
            assert(path.endsWith('/model-sync/'+candidate.token));
            receipts.push(JSON.parse(options.body));
            return{applied:failure==='none'};
        }});
        await window.nekoChatSync.notifyMediaChanged();
        assert.deepEqual(receipts[0],{loaded:failure!=='configuration'&&failure!=='not_ready'});
        if(failure==='configuration'||failure==='not_ready')assert(receipts.every(receipt=>!receipt.loaded));
        if(failure==='none'){
            assert.equal(reloads.length,1);
            assert.deepEqual(toasts,[]);
        }else{
            assert(reloads.length>=2);
            assert(reloads.slice(1).every(reload=>reload.name==='Neko'&&!reload.options.temporaryConfig));
            assert.deepEqual(toasts,restoration==='role_changed'?[]:[['app.modelSwitchFailed',3000]]);
        }
    })().catch(error=>{console.error(error);process.exitCode=1;});
    """.replace('FAILURE', json.dumps(failure)).replace('RESTORATION', json.dumps(restoration)))


@pytest.mark.parametrize('first_result', ['success', 'empty', 'error', 'role_changed', 'switching', 'switch_finished'])
def test_candidate_fetch_has_one_flight_and_releases_every_early_exit(first_result):
    run_script(r"""(async()=>{
        let release, reads=0, receipts=0, reloads=0;
        const toasts=[],candidate={token:'candidate-token',path:'/user_live2d/new/model.model3.json',name:'Neko'};
        window.live2dManager={getCurrentModel(){return{};},_modelLoadState:'ready'};
        window.showStatusToast=(...args)=>toasts.push(args);
        window.handleModelReload=async(name,options)=>{reloads++;window.live2dManager._lastLoadedModelPath=options.temporaryConfig.model_path;};
        global.fetch=async(path)=>{
            if(path.endsWith('/status'))return{ok:true,json:async()=>({characters:[{displayName:'Neko',characterSyncId:original.characterSyncId}]})};
            if(path.endsWith('/model-sync')){
                reads++;
                if(reads===1)return await new Promise(resolve=>{release=resolve;});
                return{ok:true,json:async()=>({})};
            }
            receipts++;
            return{ok:true,json:async()=>({applied:receipts===1})};
        };
        const first=window.nekoChatSync.notifyMediaChanged();
        await new Promise(resolve=>setImmediate(resolve));
        const second=window.nekoChatSync.notifyMediaChanged();
        await new Promise(resolve=>setImmediate(resolve));
        assert.equal(reads,1);
        if(RESULT==='role_changed')window.lanlan_config.lanlan_name='Other';
        if(RESULT==='switching'||RESULT==='switch_finished')window.appState={
            isSwitchingCatgirl:RESULT==='switching',_switchAttemptCounter:1};
        release({ok:RESULT!=='error',json:async()=>RESULT==='error'?{detail:'chat_sync_unavailable'}:RESULT==='empty'?{}:{candidate}});
        await Promise.all([first,second]);
        assert.equal(receipts,RESULT==='success'?1:0);
        assert.equal(reloads,RESULT==='success'?1:0);
        assert.deepEqual(toasts,[]);
        window.lanlan_config.lanlan_name='Neko';
        if(window.appState)window.appState.isSwitchingCatgirl=false;
        await window.nekoChatSync.notifyMediaChanged();
        assert.equal(reads,2);
    })().catch(error=>{console.error(error);process.exitCode=1;});
    """.replace('RESULT', json.dumps(first_result)))


@pytest.mark.parametrize('failed', [False, True])
@pytest.mark.parametrize('switch_finished', [False, True])
def test_switch_during_candidate_load_does_not_confirm_fail_or_restore_the_old_role(failed, switch_finished):
    run_script(r"""(async()=>{
        let release;
        const reloads=[],receipts=[],toasts=[];
        const candidate={token:'candidate-token',path:'/candidate.model3.json',name:'Neko'};
        window.appState={isSwitchingCatgirl:false,_switchAttemptCounter:1};
        window.showStatusToast=(...args)=>toasts.push(args);
        window.live2dManager={getCurrentModel(){return{};},_modelLoadState:'ready',_lastLoadedModelPath:candidate.path};
        window.handleModelReload=async(name,options)=>{
            reloads.push(options);
            await new Promise(resolve=>{release=resolve;});
            if(FAILED)throw new Error('model_role_changed');
        };
        global.fetch=async(path,options)=>({ok:true,json:async()=>{
            if(path.endsWith('/status'))return{characters:[{displayName:'Neko',characterSyncId:original.characterSyncId}]};
            if(path.endsWith('/model-sync'))return{candidate};
            receipts.push(options.body);return{applied:false};
        }});
        const pending=window.nekoChatSync.notifyMediaChanged();
        await new Promise(resolve=>setImmediate(resolve));
        assert.equal(typeof release,'function');
        window.appState._switchAttemptCounter++;
        window.appState.isSwitchingCatgirl=!FINISHED;
        release();await pending;
        assert.equal(reloads.length,1);
        assert.deepEqual(receipts,[]);
        assert.deepEqual(toasts,[]);
    })().catch(error=>{console.error(error);process.exitCode=1;});
    """.replace('FAILED', json.dumps(failed)).replace('FINISHED', json.dumps(switch_finished)))


def test_switch_while_reporting_a_real_load_failure_cannot_restore_the_old_role():
    run_script(r"""(async()=>{
        let release, reloads=0;
        const candidate={token:'candidate-token',path:'/candidate.model3.json',name:'Neko'},toasts=[],receipts=[];
        window.appState={isSwitchingCatgirl:false,_switchAttemptCounter:1};
        window.live2dManager={};
        window.showStatusToast=(...args)=>toasts.push(args);
        window.handleModelReload=async()=>{reloads++;throw new Error('load_failed');};
        global.fetch=async(path,options)=>({ok:true,json:async()=>{
            if(path.endsWith('/status'))return{characters:[{displayName:'Neko',characterSyncId:original.characterSyncId}]};
            if(path.endsWith('/model-sync'))return{candidate};
            receipts.push(JSON.parse(options.body));
            return await new Promise(resolve=>{release=resolve;});
        }});
        const pending=window.nekoChatSync.notifyMediaChanged();
        await new Promise(resolve=>setImmediate(resolve));
        window.appState.isSwitchingCatgirl=true;
        window.appState._switchAttemptCounter++;
        release({applied:false});await pending;
        assert.equal(reloads,1);
        assert.deepEqual(receipts,[{loaded:false}]);
        assert.deepEqual(toasts,[]);
    })().catch(error=>{console.error(error);process.exitCode=1;});
    """)


@pytest.mark.parametrize('action', ['cloud', 'local', 'retry'])
@pytest.mark.parametrize('context', ['same', 'role_changed', 'closed'])
def test_model_action_failure_is_visible_only_in_its_current_dialog(action, context):
    run_script(r"""(async()=>{
        window.t=(key,values={})=>key+JSON.stringify(values);
        const create=document.createElement;
        document.createElement=()=>{
            const node=create(),query=node.querySelector.bind(node);
            node.querySelector=selector=>selector==='[data-sync-model]'?node.children.find(child=>'syncModel' in child.dataset):query(selector);
            return node;
        };
        let reject;
        global.fetch=async(path)=>{
            if(path.endsWith('/status'))return{ok:true,json:async()=>({characters:[{displayName:'Neko',characterSyncId:original.characterSyncId,binding:{enabled:true}}]})};
            if(path.endsWith('/model-sync'))return{ok:true,json:async()=>ACTION==='retry'?{failed:true}:{conflict:true}};
            return await new Promise((resolve,fail)=>{reject=fail;});
        };
        await window.nekoChatSync.openSettings();
        const modal=body.children[0],panel=modal.querySelector('[data-sync-model]');
        const button=panel.children.find(child=>child.textContent.startsWith('cloudModel.'+({cloud:'useCloud',local:'keepLocal',retry:'retry'}[ACTION])));
        const status=modal.children.find(child=>child.className==='chat-sync-status'), before=status.textContent;
        const pending=button.events.click();
        assert.equal(button.disabled,true);
        if(CONTEXT==='role_changed')window.lanlan_config.lanlan_name='Other';
        if(CONTEXT==='closed')modal.close();
        reject(new Error('chat_sync_unavailable'));
        await pending;
        assert.equal(button.disabled,false);
        if(CONTEXT==='same')assert(status.textContent.includes('chatSync.errorNetwork')&&status.textContent.includes('chat_sync_network_unavailable'));
        else assert.equal(status.textContent,before);
    })().catch(error=>{console.error(error);process.exitCode=1;});
    """.replace('ACTION', json.dumps(action)).replace('CONTEXT', json.dumps(context)))


@pytest.mark.parametrize('lost_confirmation', ['before_commit', 'after_commit'])
def test_model_confirmation_transport_loss_keeps_renderer_success_retryable(lost_confirmation):
    run_script(r"""(async()=>{
        const loss=LOSS,receipts=[],reloads=[];
        let candidate={token:'candidate-token',path:'/user_live2d/candidate/model.model3.json',name:'Neko'};
        const candidatePath=candidate.path;
        let saved='/user_live2d/original/model.model3.json',lost=false,failed=false;
        window.live2dManager={currentModel:{},_lastLoadedModelPath:saved,_modelLoadState:'ready',
            getCurrentModel(){return this.currentModel;}};
        window.showStatusToast=()=>{};
        window.handleModelReload=async(name,options)=>{
            assert.equal(name,'Neko');
            const path=options.temporaryConfig?options.temporaryConfig.model_path:saved;
            reloads.push(path);
            window.live2dManager._lastLoadedModelPath=path;
        };
        global.fetch=async(path,options)=>{
            let value;
            if(path.endsWith('/status'))value={characters:[{displayName:'Neko',characterSyncId:original.characterSyncId}]};
            else if(path.endsWith('/model-sync'))value=candidate?{candidate}:{failed};
            else{
                const receipt=JSON.parse(options.body);receipts.push(receipt);
                if(!lost){
                    lost=true;
                    if(loss==='after_commit'){saved=candidatePath;candidate=null;}
                    throw new Error('chat_sync_unavailable');
                }
                if(!receipt.loaded){failed=true;candidate=null;}
                else{saved=candidatePath;candidate=null;}
                value={applied:receipt.loaded};
            }
            return{ok:true,json:async()=>value};
        };
        await window.nekoChatSync.notifyMediaChanged();
        assert.deepEqual(receipts,[{loaded:true}]);
        assert.equal(failed,false);
        assert.equal(window.live2dManager._lastLoadedModelPath,saved);
        assert.deepEqual(reloads,[candidatePath,saved]);
        assert.equal(Boolean(candidate),loss==='before_commit');
        await window.nekoChatSync.notifyMediaChanged();
        assert(receipts.every(receipt=>receipt.loaded));
        assert.equal(receipts.length,loss==='before_commit'?2:1);
        assert.equal(candidate,null);
        assert.equal(window.live2dManager._lastLoadedModelPath,candidatePath);
    })().catch(error=>{console.error(error);process.exitCode=1;});
    """.replace('LOSS', json.dumps(lost_confirmation)))


def test_model_flight_and_action_error_in_a_real_chromium_page():
    from playwright.sync_api import sync_playwright
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.set_content('<div id="live2d-container"></div>')
        page.evaluate(r"""() => {
            window.lanlan_config={lanlan_name:'Neko'};
            window.t=(key,values={})=>key==='chatSync.errorDetail'?values.message+':'+values.code:key;
            window.calls={reads:0,receipts:0,reloads:0,toasts:[]};
            window.live2dManager={_modelLoadState:'ready',getCurrentModel(){return{};}};
            window.showStatusToast=(...args)=>calls.toasts.push(args);
            window.handleModelReload=async(name,options)=>{calls.reloads++;live2dManager._lastLoadedModelPath=options.temporaryConfig.model_path;};
            window.fetch=async(path)=>{
                if(path.endsWith('/status'))return{ok:true,json:async()=>({characters:[{displayName:'Neko',characterSyncId:'a'.repeat(32),binding:{enabled:true}}]})};
                if(path.endsWith('/model-sync')){
                    calls.reads++;
                    if(calls.reads===1)return await new Promise(resolve=>{window.releaseModel=resolve;});
                    return{ok:true,json:async()=>({conflict:true})};
                }
                if(path.endsWith('/model-sync-action'))return{ok:false,json:async()=>({detail:'chat_sync_unavailable'})};
                calls.receipts++;
                return{ok:true,json:async()=>({applied:calls.receipts===1})};
            };
        }""")
        _install_chat_sync(page)
        result = page.evaluate(r"""async() => {
            const first=nekoChatSync.notifyMediaChanged();
            while(!window.releaseModel)await new Promise(resolve=>setTimeout(resolve,0));
            const second=nekoChatSync.notifyMediaChanged();
            await new Promise(resolve=>setTimeout(resolve,0));
            const reads=calls.reads;
            releaseModel({ok:true,json:async()=>({candidate:{token:'candidate-token',path:'/new.model3.json',name:'Neko'}})});
            await Promise.all([first,second]);
            return{reads,...calls};
        }""")
        assert result == {'reads': 1, 'receipts': 1, 'reloads': 1, 'toasts': []}
        page.evaluate('nekoChatSync.openSettings()')
        page.get_by_role('button', name='cloudModel.useCloud', exact=True).click()
        page.locator('.chat-sync-status').filter(has_text='chat_sync_unavailable').wait_for()
        assert page.get_by_role('button', name='cloudModel.useCloud', exact=True).is_enabled()
        assert not errors
        browser.close()


@pytest.mark.parametrize('code,key', [
    ('chat_sync_account_mismatch', 'errorAccountMismatch'),
    ('chat_sync_writer_recovery_required', 'errorWriterRecovery'),
    ('chat_sync_unavailable', 'errorUnavailable'),
    ('chat_sync_network_unavailable', 'errorNetwork'),
    ('chat_sync_internal_error', 'errorInternal'),
    ('chat_sync_retry_later', 'errorRetryLater'),
    ('chat_sync_session_changed', 'errorSessionChanged'),
    ('long_term_archive_subject_unavailable', 'errorArchiveSubject'),
    ('recent_write_receipt_conflict', 'errorRecentWriteUnconfirmed'),
    ('invalid_recent_write_receipt', 'errorRecentWriteUnconfirmed'),
    ('recent_memory_file_unreadable', 'errorRecentFileUnreadable'),
    ('private token from an unknown error', 'errorUnknown'),
])
def test_recovery_failure_explains_the_actual_error_and_next_step(code, key):
    """The actual recovery listener uses localized reasons without leaking arbitrary details."""
    labels = json.loads((ROOT / 'static/locales/en.json').read_text(encoding='utf-8'))['chatSync']
    run_script(r"""(async()=>{
        const labels=LABELS,code=CODE,key=KEY;
        window.t=(key,values={})=>labels[key.replace('chatSync.','')]
            .replace(/{{(.*?)}}/g,(_,name)=>values[name]);
        global.fetch=async(path)=>({ok:path.endsWith('/status'),json:async()=>path.endsWith('/status')
            ?{writerRecoveryRequired:true,characters:[{displayName:'Neko',characterSyncId:'c'.repeat(32)}]}
            :{detail:code}});
        await window.nekoChatSync.openSettings();
        const modal=body.children[0],recover=modal.querySelector('[data-sync-action="recover"]');
        await recover.events.click();
        const shown=modal.querySelectorAll('*').find(node=>node.className==='chat-sync-status').textContent;
        assert(shown.includes(labels[key]));
        if(key==='errorUnknown')assert(!shown.includes(code));
        else assert(shown.includes(code));
        assert.equal(recover.disabled,false);
    })().catch(error=>{console.error(error);process.exitCode=1;});
    """.replace('LABELS', json.dumps(labels)).replace('CODE', json.dumps(code)).replace('KEY', json.dumps(key)))


@pytest.mark.parametrize('source', ['setup', 'binding'])
def test_opening_sync_settings_shows_the_retained_failure_without_retrying(source):
    """A local status read keeps setup and channel errors visible across dialog openings."""
    run_script(r"""(async()=>{
        const requests=[];
        window.t=(key,values={})=>key+JSON.stringify(values);
        global.fetch=async(path)=>{requests.push(path);return{ok:true,json:async()=>({characters:[{
            displayName:'Neko',characterSyncId:'c'.repeat(32),
            syncSetupError:SOURCE==='setup'?'chat_sync_account_mismatch':null,
            binding:{writerRecoveryRequired:true,lastSyncError:SOURCE==='binding'?'chat_sync_account_mismatch':null}
        }]})};};
        await window.nekoChatSync.openSettings();
        const shown=body.children[0].querySelectorAll('*').find(node=>node.className==='chat-sync-status').textContent;
        assert(shown.includes('errorAccountMismatch')&&shown.includes('chat_sync_account_mismatch'));
        assert.deepEqual(requests,['/api/chat-sync/status']);
    })().catch(error=>{console.error(error);process.exitCode=1;});
    """.replace('SOURCE', json.dumps(source)))


def test_sync_settings_reports_pending_work():
    run_script(r"""(async()=>{
        window.t=(key,values={})=>key+JSON.stringify(values);
        global.fetch=async()=>({ok:true,json:async()=>({characters:[{
            displayName:'Neko',characterSyncId:original.characterSyncId,binding:{pendingOriginals:3,
                pendingDeletions:2}
        }]})});
        await window.nekoChatSync.openSettings();
        const shown=body.children[0].querySelectorAll('*').find(node=>node.className==='chat-sync-status').textContent;
        assert(shown.includes('chatSync.pending')&&shown.includes('"originals":3')&&shown.includes('"deletions":2'));
    })().catch(error=>{console.error(error);process.exitCode=1;});
    """)


def test_sync_settings_separates_healthy_recent_chats_from_a_model_failure():
    labels = json.loads((ROOT / 'static/locales/en.json').read_text(encoding='utf-8'))['chatSync']
    run_script(r"""(async()=>{
        const labels=LABELS;
        window.t=(key,values={})=>labels[key.replace('chatSync.','')].replace(/{{(.*?)}}/g,(_,name)=>values[name]);
        global.fetch=async path=>({ok:true,json:async()=>path.endsWith('/status')?{characters:[{
            displayName:'Neko',characterSyncId:original.characterSyncId,binding:{enabled:true,
                lastSyncError:'chat_sync_internal_error',channelStatus:{
                    pull:{status:'success',lastSuccessAt:1000},
                    model:{status:'error',lastError:'chat_sync_internal_error'}
                }}
        }]}:{}});
        await window.nekoChatSync.openSettings();
        const modal=body.children[0], shown=modal.children.find(node=>node.className==='chat-sync-status').textContent;
        assert(shown.includes('Recent chats: Last sync succeeded'));
        assert(shown.includes('Model: Needs attention'));
        assert(shown.includes('Long-term memory: Waiting for sync'));
        assert(shown.includes(labels.errorInternal));
        assert(!shown.includes(labels.errorNetwork));
        assert.equal(shown.split('chat_sync_internal_error').length,2);
        assert.equal(modal.querySelector('[data-sync-action="recover"]').disabled,true);
    })().catch(error=>{console.error(error);process.exitCode=1;});
    """.replace('LABELS', json.dumps(labels)))


@pytest.mark.parametrize('code,key', [
    ('long_term_memory_conflict_unresolved', 'errorRetryLater'),
    ('long_term_memory_upload_refused', 'errorRetryLater'),
    ('long_term_memory_upload_unsupported', 'errorRetryLater'),
    ('chat_sync_closing', 'errorUnavailable'),
])
def test_long_term_retry_and_shutdown_reasons_are_not_displayed_as_internal_errors(code, key):
    labels = json.loads((ROOT / 'static/locales/en.json').read_text(encoding='utf-8'))['chatSync']
    run_script(r"""(async()=>{
        const labels=LABELS,code=CODE;
        window.t=(key,values={})=>labels[key.replace('chatSync.','')].replace(/{{(.*?)}}/g,(_,name)=>values[name]);
        global.fetch=async()=>({ok:true,json:async()=>({characters:[{
            displayName:'Neko',characterSyncId:original.characterSyncId,binding:{enabled:true,
                channelStatus:{long_term:{status:'error',lastError:code}}}
        }]})});
        await window.nekoChatSync.openSettings();
        const shown=body.children[0].children.find(node=>node.className==='chat-sync-status').textContent;
        assert(shown.includes(labels[KEY])&&shown.includes(code));
        assert(!shown.includes(labels.errorInternal));
    })().catch(error=>{console.error(error);process.exitCode=1;});
    """.replace('LABELS', json.dumps(labels)).replace('CODE', json.dumps(code)).replace('KEY', json.dumps(key)))


@pytest.mark.parametrize('issue', ['model_load', 'model_conflict', 'profile_conflict', 'profile_pending', 'model_pending', 'model_upload_pending', 'recent_pending', 'binding_pending'])
def test_sync_settings_does_not_report_unresolved_model_or_profile_work_as_successful(issue):
    run_script(r"""(async()=>{
        window.t=(key,values={})=>key+JSON.stringify(values);
        // These cases exercise the model panel as well as the status summary.
        const create=document.createElement;
        document.createElement=()=>{
            const node=create(),query=node.querySelector.bind(node);
            node.querySelector=selector=>selector==='[data-sync-model]'?node.children.find(child=>'syncModel' in child.dataset):query(selector);
            return node;
        };
        const channel={status:'success',lastSuccessAt:1000};
        global.fetch=async path=>({ok:true,json:async()=>path.endsWith('/status')?{characters:[{
            displayName:'Neko',characterSyncId:original.characterSyncId,syncPending:ISSUE==='binding_pending',
            binding:{enabled:ISSUE!=='binding_pending',pendingOriginals:ISSUE==='recent_pending'?2:0,
                channelStatus:{pull:channel,model:channel,profile:channel},
                profile:{conflict:ISSUE==='profile_conflict',pending:ISSUE==='profile_pending'}}
        }]}:{failed:ISSUE==='model_load',conflict:ISSUE==='model_conflict',candidate:ISSUE==='model_pending'?{}:null,
            pending:ISSUE==='model_upload_pending'}});
        await window.nekoChatSync.openSettings();
        const modal=body.children[0], shown=modal.children.find(node=>node.className==='chat-sync-status').textContent;
        const label=ISSUE.startsWith('model')?'channelModel':ISSUE.startsWith('profile')?'channelProfile':'channelRecent';
        assert(shown.includes('"channel":"chatSync.'+label+'{}","status":"chatSync.'+
            (ISSUE.endsWith('_pending')?'channelWaiting':'channelError')+'{}"'));
        if(!['recent_pending','binding_pending'].includes(ISSUE))
            assert(shown.includes('"channel":"chatSync.channelRecent{}","status":"chatSync.channelSuccess{}"'));
        if(ISSUE==='model_conflict'){
            const panel=modal.querySelector('[data-sync-model]'),button=panel.children.find(node=>node.textContent==='cloudModel.useCloud{}');
            await intervals.find(item=>item.delay===5000).callback();
            assert.equal(panel.children.find(node=>node.textContent==='cloudModel.useCloud{}'),button);
        }
    })().catch(error=>{console.error(error);process.exitCode=1;});
    """.replace('ISSUE', json.dumps(issue)))


@pytest.mark.parametrize('extra_error', [None, 'long_term_memory_capacity_exceeded', 'long_term_memory_wipe_blocked'])
@pytest.mark.parametrize('enabled', [False, True])
def test_staged_long_term_memory_waits_without_masking_actual_failures(extra_error, enabled):
    labels = json.loads((ROOT / 'static/locales/en.json').read_text(encoding='utf-8'))['chatSync']
    run_script(r"""(async()=>{
        const labels=LABELS,extra=EXTRA,enabled=ENABLED;
        window.t=(key,values={})=>labels[key.replace('chatSync.','')].replace(/{{(.*?)}}/g,(_,name)=>values[name]);
        global.fetch=async path=>({ok:true,json:async()=>path.endsWith('/status')?{characters:[{
            displayName:'Neko',characterSyncId:original.characterSyncId,binding:{enabled,
                localMemoryDiagnostics:['long_term_memory_incoming_pending',extra].filter(Boolean),
                channelStatus:{long_term:{status:'waiting',lastSuccessAt:null}}}
        }]}:{}});
        await window.nekoChatSync.openSettings();
        const shown=body.children[0].children.find(node=>node.className==='chat-sync-status').textContent;
        assert(shown.includes('Long-term memory: '+(!enabled?labels.channelDisabled:extra?labels.channelError:labels.channelWaiting)));
        if(enabled&&!extra)assert(shown.includes(labels.errorLongTermPending));
        if(extra){
            assert.equal(shown.includes(extra),enabled);
            if(enabled&&extra==='long_term_memory_wipe_blocked')assert(shown.includes(labels.errorLongTermWipeBlocked));
        }
    })().catch(error=>{console.error(error);process.exitCode=1;});
    """.replace('LABELS', json.dumps(labels)).replace('EXTRA', json.dumps(extra_error)).replace('ENABLED', json.dumps(enabled)))


def test_home_page_says_a_blocked_deletion_waits_until_it_is_answered_or_closed():
    run_script(r"""(async()=>{
        const role=(name,uid,wipe,enabled=true)=>({displayName:name,characterSyncId:uid.repeat(32),
            binding:{enabled,localMemoryDiagnostics:[],channelStatus:{},...(wipe?{longTermWipe:wipe}:{})}});
        const wipe=(revision,choice=null)=>({bindingId:'d'.repeat(32),generation:3,revision,completedAt:revision*10,choice});
        let characters=[role('Other','e',wipe(4)),role('Off','f',wipe(5),false),role('Neko','c',wipe(7))];
        global.fetch=async path=>({ok:true,json:async()=>path.endsWith('/status')?{characters}:{}});
        const poll=()=>window.nekoChatSync.notifyMediaChanged();
        const notices=()=>body.children.filter(node=>node.id==='neko-memory-sync-notice');
        const find=(node,label)=>node.children.find(child=>child.textContent===label);

        // The chat window and the character manager run the same script without the stage: no notice there.
        await window.nekoChatSync.openSettings('Neko');
        assert.equal(notices().length,0);
        body.children[0].close();

        window.live2dManager={};window.handleModelReload=async()=>{};
        await poll();
        let [notice]=notices();
        // The character on stage comes first, one notice at a time.
        assert.equal(notices().length,1);
        assert(find(notice,'chatSync.wipeNotice:Neko'));
        await poll();
        assert.equal(notices()[0],notice);
        await find(notice,'chatSync.wipeNoticeOpen').events.click();
        assert.equal(body.children[0].open,true);

        body.children[0].close();

        // A rename changes the text and the character the button opens, for the same version.
        characters[2].displayName='Renamed';window.lanlan_config.lanlan_name='Renamed';
        await poll();
        [notice]=notices();
        assert(find(notice,'chatSync.wipeNotice:Renamed'));
        await find(notice,'chatSync.wipeNoticeOpen').events.click();
        assert(body.children[0].querySelectorAll('*').some(node=>node.textContent==='chatSync.wipeQuestion'));
        body.children[0].close();
        characters[2].displayName='Neko';window.lanlan_config.lanlan_name='Neko';
        await poll();
        [notice]=notices();

        // Closing it moves on to the next character and stays closed for that version only.
        const close=notice.children[notice.children.length-1];
        assert.equal(close.className,'nk-popup__close');
        close.events.click();
        await poll();
        assert.equal(notices().length,1);
        assert(find(notices()[0],'chatSync.wipeNotice:Other'));
        characters=[role('Other','e',wipe(4,'keep')),role('Neko','c',wipe(7))];
        await poll();
        assert.equal(notices().length,0);
        characters=[role('Neko','c',wipe(8))];
        await poll();
        assert(find(notices()[0],'chatSync.wipeNotice:Neko'));

        // Labels follow the language, and an applied inbox takes the notice away.
        window.t=key=>'new '+key;
        windowEvents.localechange();
        assert(find(notices()[0],'new chatSync.wipeNotice'));
        characters=[role('Neko','c',null)];
        await poll();
        assert.equal(notices().length,0);
    })().catch(error=>{console.error(error);process.exitCode=1;});
    """)


def test_an_outdated_status_does_not_bring_a_settled_notice_back():
    run_script(r"""(async()=>{
        const wipe={bindingId:'d'.repeat(32),generation:3,revision:7,completedAt:70,choice:null};
        const answers=[];
        const status=withWipe=>({characters:[{displayName:'Neko',characterSyncId:'c'.repeat(32),
            binding:{enabled:true,channelStatus:{},...(withWipe?{longTermWipe:wipe}:{})}}]});
        global.fetch=async path=>({ok:true,json:()=>path.endsWith('/status')
            ?new Promise(resolve=>answers.push(resolve)):Promise.resolve({})});
        window.live2dManager={};window.handleModelReload=async()=>{};
        const settle=async(index,value)=>{while(!answers[index])await new Promise(setImmediate);answers[index](value);};
        const notices=()=>body.children.filter(node=>node.id==='neko-memory-sync-notice').length;
        const early=window.nekoChatSync.notifyMediaChanged(),late=window.nekoChatSync.notifyMediaChanged();
        await settle(1,status(false));await late;
        assert.equal(notices(),0);
        // Asked before the answer was saved, answered after it.
        await settle(0,status(true));await early;
        assert.equal(notices(),0);
        const next=window.nekoChatSync.notifyMediaChanged();
        await settle(2,status(true));await next;
        assert.equal(notices(),1);
    })().catch(error=>{console.error(error);process.exitCode=1;});
    """)


def test_a_dialog_for_another_character_does_not_try_its_model_on_stage():
    run_script(r"""(async()=>{
        const role=(name,uid)=>({displayName:name,characterSyncId:uid.repeat(32),binding:{enabled:true,channelStatus:{}}});
        const asked=[],posts=[];
        global.fetch=async(path,options)=>{
            if(path.endsWith('/status'))return{ok:true,json:async()=>({characters:[role('Neko','c'),role('Other','e')]})};
            if(options&&options.method==='POST')posts.push(path);else asked.push(path);
            return{ok:true,json:async()=>path.includes('e'.repeat(32))?{candidate:{name:'Other',path:'/m.json',token:'t'}}:{}};
        };
        global.document.getElementById=()=>headerButton;
        window.live2dManager={};window.handleModelReload=async()=>{throw new Error('Not the character on stage');};
        await window.nekoChatSync.openSettings('Other');
        asked.length=0;
        await window.nekoChatSync.notifyMediaChanged();
        // Reporting a model that never got its turn as failed would drop the download.
        assert.deepEqual(posts,[]);
        assert(asked.length&&asked.every(path=>path.includes('c'.repeat(32))));
    })().catch(error=>{console.error(error);process.exitCode=1;});
    """)


@pytest.mark.parametrize('choice', ['keep', 'apply'])
@pytest.mark.parametrize('outcome', ['applied', 'saved', 'version_changed'])
def test_blocked_deletion_asks_once_per_version_and_sends_the_answer_for_it(choice, outcome):
    labels = json.loads((ROOT / 'static/locales/en.json').read_text(encoding='utf-8'))['chatSync']
    run_script(r"""(async()=>{
        const labels=LABELS,choice=CHOICE,outcome=OUTCOME,posts=[];
        window.t=(key,values={})=>labels[key.replace('chatSync.','')].replace(/{{(.*?)}}/g,(_,name)=>values[name]);
        const grant={bindingId:'d'.repeat(32),generation:3};
        let wipe={...grant,revision:7,completedAt:2000,choice:null};
        global.fetch=async(path,options)=>{
            if(path.endsWith('/status'))return{ok:true,json:async()=>({characters:[{
                displayName:'Neko',characterSyncId:original.characterSyncId,binding:{enabled:true,
                    localMemoryDiagnostics:wipe?['long_term_memory_wipe_blocked','long_term_memory_incoming_pending']:[],
                    ...(wipe?{longTermWipe:wipe}:{}),channelStatus:{long_term:{status:'waiting'}}}
            }]})};
            if(path.endsWith('/model-sync'))return{ok:true,json:async()=>({})};
            assert.equal(path,'/api/chat-sync/characters/'+original.characterSyncId+'/long-term-memory/wipe-decision');
            posts.push(JSON.parse(options.body));
            if(outcome==='version_changed'){
                // The same role was paused and enabled again while the answer was on its way.
                grant.generation=5;
                wipe={...grant,revision:7,completedAt:2000,choice:null};
                return{ok:false,json:async()=>({detail:'long_term_memory_wipe_changed'})};
            }
            wipe=outcome==='applied'?null:{...wipe,choice};
            return{ok:true,json:async()=>({accepted:true,applied:outcome==='applied'})};
        };
        await window.nekoChatSync.openSettings();
        const modal=body.children[0],label=choice==='keep'?labels.wipeKeep:labels.wipeApply;
        const all=()=>modal.querySelectorAll('*'),button=()=>all().find(node=>node.textContent===label);
        assert(all().some(node=>node.textContent===labels.wipeQuestion));
        // A background read of the same version keeps the buttons the user may be focusing.
        const first=button();
        await intervals.find(item=>item.delay===5000).callback();
        assert.equal(button(),first);
        await first.events.click();
        assert.deepEqual(posts,[{choice,bindingId:grant.bindingId,generation:3,revision:7,completedAt:2000}]);
        const shown=modal.children.find(node=>node.className==='chat-sync-status').textContent;
        if(outcome==='applied')assert.equal(button(),undefined);
        if(outcome==='saved'){
            assert(all().some(node=>node.textContent===labels.wipeChosen));
            assert.equal(button().disabled,true);
        }
        if(outcome==='version_changed'){
            assert(shown.includes(labels.errorLongTermWipeChanged));
            await button().events.click();
            assert.deepEqual(posts[1],{choice,bindingId:grant.bindingId,generation:5,revision:7,completedAt:2000});
        }
    })().catch(error=>{console.error(error);process.exitCode=1;});
    """.replace('LABELS', json.dumps(labels)).replace('CHOICE', json.dumps(choice)).replace('OUTCOME', json.dumps(outcome)))


@pytest.mark.parametrize('action', ['recovery', 'cloud', 'retry'])
@pytest.mark.parametrize('reset', ['next_action', 'reopen', 'character'])
def test_action_failure_survives_polling_until_its_operation_or_context_changes(action, reset):
    run_script(r"""(async()=>{
        const action=ACTION,reset=RESET,create=document.createElement;
        window.t=(key,values={})=>key+JSON.stringify(values);
        document.createElement=()=>{
            const node=create(),query=node.querySelector.bind(node);
            node.querySelector=selector=>selector==='[data-sync-model]'?node.children.find(child=>'syncModel' in child.dataset):query(selector);
            return node;
        };
        let fail=true,readFails=false;
        const code=action==='recovery'?'chat_sync_account_mismatch':'cloud_model_upload_unavailable';
        global.fetch=async(path,options)=>{
            if(path.endsWith('/status')){
                if(readFails)throw new TypeError('private transport details');
                return{ok:true,json:async()=>({writerRecoveryRequired:action==='recovery'&&fail,characters:[{
                    displayName:window.lanlan_config.lanlan_name,characterSyncId:original.characterSyncId,binding:{enabled:true}
                }]})};
            }
            if(path.endsWith('/model-sync'))return{ok:true,json:async()=>({conflict:action==='cloud',failed:action==='retry'})};
            assert.equal(options.method,'POST');
            return{ok:!fail,json:async()=>fail?{detail:code}:{deletions:{count:0}}};
        };
        await window.nekoChatSync.openSettings();
        const modal=body.children[0],shown=()=>modal.children.find(node=>node.className==='chat-sync-status').textContent;
        const button=action==='recovery'?modal.querySelector('[data-sync-action="recover"]')
            :modal.querySelector('[data-sync-model]').children.find(node=>node.textContent==='cloudModel.'+(action==='cloud'?'useCloud':'retry')+'{}');
        await button.events.click();
        assert(shown().includes(code));
        const poll=intervals.find(item=>item.delay===5000).callback;
        await poll();assert(shown().includes(code));
        readFails=true;await poll();assert(shown().includes(code));assert(!shown().includes('private'));
        readFails=false;await poll();assert(shown().includes(code));
        fail=false;
        if(reset==='next_action')await button.events.click();
        else{
            modal.close();
            if(reset==='character')window.lanlan_config.lanlan_name='Other';
            await window.nekoChatSync.openSettings();
        }
        assert(!shown().includes(code));
        await intervals.filter(item=>item.delay===5000).at(-1).callback();
        assert(!shown().includes(code));
    })().catch(error=>{console.error(error);process.exitCode=1;});
    """.replace('ACTION', json.dumps(action)).replace('RESET', json.dumps(reset)))


@pytest.mark.parametrize('action', ['recovery', 'cloud', 'local', 'retry'])
def test_successful_action_does_not_persist_its_status_refresh_failure(action):
    run_script(r"""(async()=>{
        const action=ACTION,create=document.createElement;
        window.t=(key,values={})=>key+JSON.stringify(values);
        document.createElement=()=>{
            const node=create(),query=node.querySelector.bind(node);
            node.querySelector=selector=>selector==='[data-sync-model]'?node.children.find(child=>'syncModel' in child.dataset):query(selector);
            return node;
        };
        let written=false,readFailure=true,writes=0;
        global.fetch=async(path,options)=>{
            if(path.endsWith('/status')){
                if(written&&readFailure){readFailure=false;throw new TypeError('private status-read details');}
                return{ok:true,json:async()=>({writerRecoveryRequired:action==='recovery'&&!written,characters:[{
                    displayName:'Neko',characterSyncId:original.characterSyncId,binding:{enabled:true}
                }]})};
            }
            if(path.endsWith('/model-sync'))return{ok:true,json:async()=>({
                conflict:!written&&['cloud','local'].includes(action),failed:!written&&action==='retry'
            })};
            assert.equal(options.method,'POST');
            writes++;written=true;
            return{ok:true,json:async()=>({deletions:{count:2}})};
        };
        await window.nekoChatSync.openSettings();
        const modal=body.children[0],shown=()=>modal.children.find(node=>node.className==='chat-sync-status').textContent;
        const key={cloud:'useCloud',local:'keepLocal',retry:'retry'}[action];
        const button=action==='recovery'?modal.querySelector('[data-sync-action="recover"]')
            :modal.querySelector('[data-sync-model]').children.find(node=>node.textContent==='cloudModel.'+key+'{}');
        await button.events.click();
        assert.equal(writes,1);
        assert(shown().includes('chat_sync_network_unavailable'));
        assert(!shown().includes('private'));
        if(action==='recovery')assert(shown().includes('chatSync.recoveryChecked'));
        await intervals.find(item=>item.delay===5000).callback();
        assert.equal(writes,1);
        assert(!shown().includes('chat_sync_network_unavailable'));
        if(action==='recovery'){
            assert(shown().includes('chatSync.recoveryChecked'));
            assert(shown().includes('chatSync.recoveryCloudCopiesKept'));
        }else assert.equal(modal.querySelector('[data-sync-model]').children.length,0);
    })().catch(error=>{console.error(error);process.exitCode=1;});
    """.replace('ACTION', json.dumps(action)))


def test_writer_recovery_notice_yields_to_a_new_verification_requirement():
    run_script(r"""(async()=>{
        window.t=(key,values={})=>key+JSON.stringify(values);
        let needsRecovery=true;
        global.fetch=async path=>({ok:true,json:async()=>{
            if(path.endsWith('/status'))return{writerRecoveryRequired:needsRecovery,characters:[{
                displayName:'Neko',characterSyncId:original.characterSyncId,binding:{enabled:true}
            }]};
            assert(path.endsWith('/recovery/preview'));
            needsRecovery=false;return{deletions:{count:0}};
        }});
        await window.nekoChatSync.openSettings();
        const modal=body.children[0],shown=()=>modal.children.find(node=>node.className==='chat-sync-status').textContent;
        await modal.querySelector('[data-sync-action="recover"]').events.click();
        const poll=intervals.find(item=>item.delay===5000).callback;
        await poll();assert(shown().includes('chatSync.recoveryChecked'));
        needsRecovery=true;await poll();
        assert(shown().includes('chatSync.writerRecoveryRequired'));
        assert(!shown().includes('chatSync.recoveryChecked'));
    })().catch(error=>{console.error(error);process.exitCode=1;});
    """)


@pytest.mark.parametrize('enabled', [False, True])
def test_disabled_channels_do_not_present_retained_failures_as_active_errors(enabled):
    run_script(r"""(async()=>{
        window.t=(key,values={})=>key+JSON.stringify(values);
        global.fetch=async()=>({ok:true,json:async()=>({characters:[{
            displayName:'Neko',characterSyncId:original.characterSyncId,binding:{enabled:ENABLED,
                lastSyncError:'chat_sync_internal_error',channelStatus:{
                    pull:{status:'error',lastError:'chat_sync_internal_error'}}}
        }]})});
        await window.nekoChatSync.openSettings();
        const shown=body.children[0].children.find(node=>node.className==='chat-sync-status').textContent;
        assert(shown.includes('"channel":"chatSync.channelRecent{}","status":"chatSync.'+(ENABLED?'channelError':'channelDisabled')+'{}"'));
        assert.equal(shown.includes('chat_sync_internal_error'),ENABLED);
    })().catch(error=>{console.error(error);process.exitCode=1;});
    """.replace('ENABLED', json.dumps(enabled)))


def test_open_sync_settings_refreshes_without_overlapping_and_stops_when_closed():
    run_script(r"""(async()=>{
        window.t=(key,values={})=>key+JSON.stringify(values);
        let healthy=false,release,reads=0;
        global.fetch=async path=>{
            assert(path.endsWith('/status'));reads++;
            if(reads===2)await new Promise(resolve=>{release=resolve;});
            return{ok:true,json:async()=>({characters:[{displayName:'Neko',characterSyncId:original.characterSyncId,
                binding:{lastSyncError:healthy?null:'chat_sync_internal_error'}}]})};
        };
        await window.nekoChatSync.openSettings();
        const modal=body.children[0], shown=()=>modal.children.find(node=>node.className==='chat-sync-status').textContent;
        assert(shown().includes('errorInternal'));
        const poll=intervals.find(item=>item.delay===5000).callback;
        healthy=true;
        const first=poll(),second=poll();
        assert.equal(reads,2);release();await Promise.all([first,second]);
        assert(!shown().includes('errorInternal'));
        document.visibilityState='hidden';await poll();assert.equal(reads,2);
        document.visibilityState='visible';
        await documentEvents['neko:chat-sync-history-changed']();
        await new Promise(resolve=>setImmediate(resolve));
        assert.equal(reads,3);
        modal.close();await poll();assert.equal(reads,3);
        assert.deepEqual(clearedIntervals,[1]);
    })().catch(error=>{console.error(error);process.exitCode=1;});
    """)


def test_model_action_waits_for_an_older_poll_then_reads_its_completed_result():
    run_script(r"""(async()=>{
        window.t=(key,values={})=>key+JSON.stringify(values);
        const create=document.createElement;
        document.createElement=()=>{
            const node=create(),query=node.querySelector.bind(node);
            node.querySelector=selector=>selector==='[data-sync-model]'?node.children.find(child=>'syncModel' in child.dataset):query(selector);
            return node;
        };
        let conflict=true,modelReads=0,writes=0,release;
        global.fetch=async path=>{
            if(path.endsWith('/status'))return{ok:true,json:async()=>({characters:[{
                displayName:'Neko',characterSyncId:original.characterSyncId,binding:{enabled:true}
            }]})};
            if(path.endsWith('/model-sync-action')){
                writes++;conflict=false;return{ok:true,json:async()=>({})};
            }
            assert(path.endsWith('/model-sync'));
            const snapshot={conflict};
            if(++modelReads===2)await new Promise(resolve=>{release=resolve;});
            return{ok:true,json:async()=>snapshot};
        };
        await window.nekoChatSync.openSettings();
        const panel=body.children[0].querySelector('[data-sync-model]');
        const button=panel.children.find(node=>node.textContent==='cloudModel.useCloud{}');
        const poll=intervals.find(item=>item.delay===5000).callback();
        await new Promise(resolve=>setImmediate(resolve));
        assert.equal(typeof release,'function');
        const action=button.events.click();
        await new Promise(resolve=>setImmediate(resolve));
        assert.equal(writes,1);assert.equal(modelReads,2);
        release();await Promise.all([poll,action]);
        assert.equal(modelReads,3);
        assert.equal(panel.children.length,0);
        assert.equal(writes,1);
    })().catch(error=>{console.error(error);process.exitCode=1;});
    """)


@pytest.mark.parametrize('old_result', ['success', 'failure'])
def test_sync_status_cannot_overwrite_a_reopened_dialog_for_the_same_character(old_result):
    run_script(r"""(async()=>{
        window.t=(key,values={})=>key+JSON.stringify(values);
        let release,reject,reads=0;
        global.fetch=async()=>{
            if(++reads===1)return await new Promise((resolve,fail)=>{release=resolve;reject=fail;});
            return{ok:true,json:async()=>({characters:[{displayName:'Neko',characterSyncId:original.characterSyncId}]})};
        };
        const first=window.nekoChatSync.openSettings('Neko');
        body.children[0].close();
        await window.nekoChatSync.openSettings('Neko');
        const node=body.children[0].children.find(node=>node.className==='chat-sync-status'), before=node.textContent;
        if(RESULT==='failure')reject(new Error('private transport error'));
        else release({ok:true,json:async()=>({characters:[] ,writerRecoveryRequired:true})});
        await first;
        assert.equal(node.textContent,before);
        assert.equal(intervals.filter(item=>item.delay===5000).length,2);
        assert.deepEqual(clearedIntervals,[1]);
    })().catch(error=>{console.error(error);process.exitCode=1;});
    """.replace('RESULT', json.dumps(old_result)))


@pytest.mark.parametrize('failure,key', [
    ('network', 'errorNetwork'), ('json', 'errorInternal'), ('remote_json', 'errorInternal'),
])
def test_sync_status_distinguishes_local_response_failures_from_transport_failures(failure, key):
    run_script(r"""(async()=>{
        window.t=(key,values={})=>key+JSON.stringify(values);
        global.fetch=async()=>{
            if(FAILURE==='network')throw new TypeError('private transport information');
            if(FAILURE==='remote_json')return{ok:false,json:async()=>({detail:'invalid_chat_sync_response'})};
            return {ok:false,json:async()=>{throw new SyntaxError('private server response');}};
        };
        await window.nekoChatSync.openSettings();
        const shown=body.children[0].children.find(node=>node.className==='chat-sync-status').textContent;
        assert(shown.includes(KEY));assert(!shown.includes('private'));
        if(FAILURE==='remote_json')assert(shown.includes('invalid_chat_sync_response'));
    })().catch(error=>{console.error(error);process.exitCode=1;});
    """.replace('FAILURE', json.dumps(failure)).replace('KEY', json.dumps(key)))


@pytest.mark.parametrize('failure,key', [
    ('body', 'errorNetwork'), ('abort', 'errorNetwork'), ('json', 'errorInternal'), ('unexpected', 'errorInternal'),
])
def test_response_body_failure_is_classified_without_exposing_its_content(failure, key):
    run_script(r"""(async()=>{
        window.t=(key,values={})=>key+JSON.stringify(values);
        global.fetch=async()=>{
            if(FAILURE==='json')return new Response('{"private":');
            const cause=FAILURE==='body'?new TypeError('private connection reset')
                :FAILURE==='abort'?new DOMException('private request cancelled','AbortError')
                :new Error('private unexpected body failure');
            return new Response(new ReadableStream({start(controller){controller.error(cause);}}));
        };
        await window.nekoChatSync.openSettings();
        const shown=body.children[0].children.find(node=>node.className==='chat-sync-status').textContent;
        assert(shown.includes(KEY));assert(!shown.includes('private'));
    })().catch(error=>{console.error(error);process.exitCode=1;});
    """.replace('FAILURE', json.dumps(failure)).replace('KEY', json.dumps(key)))


def test_channel_status_labels_exist_in_all_eight_locales():
    keys = {'channelRecent', 'channelLongTerm', 'channelProfile', 'channelModel', 'channelStatus',
            'channelSuccess', 'channelWaiting', 'channelError', 'channelDisabled', 'channelPaused',
            'errorUnavailable', 'errorInternal'}
    for language in ('en', 'ja', 'ko', 'zh-CN', 'zh-TW', 'ru', 'pt', 'es'):
        labels = json.loads((ROOT / 'static/locales' / (language + '.json')).read_text(encoding='utf-8'))['chatSync']
        assert all(isinstance(labels.get(key), str) and labels[key] for key in keys), language
        assert set(re.findall(r'{{(.*?)}}', labels['channelStatus'])) == {'channel', 'status'}


@pytest.mark.parametrize('transport_error', [None, 'chat_sync_login_required', 'chat_sync_unavailable'])
def test_sync_settings_explains_memory_diagnostics_alongside_transport_errors_without_retrying(transport_error):
    run_script(r"""(async()=>{
        const requests=[];
        window.t=(key,values={})=>key+JSON.stringify(values);
        global.fetch=async(path)=>{requests.push(path);return{ok:true,json:async()=>({characters:[{
            displayName:'Neko',characterSyncId:original.characterSyncId,
            binding:{lastSyncError:TRANSPORT||'long_term_memory_capacity_exceeded',localMemoryDiagnostics:[
                'long_term_memory_capacity_exceeded','long_term_memory_incoming_pending',
                'long_term_memory_evidence_capacity_exceeded','long_term_memory_evidence_trimmed']}
        }]})};};
        await window.nekoChatSync.openSettings();
        const shown=body.children[0].querySelectorAll('*').find(node=>node.className==='chat-sync-status').textContent;
        assert(shown.includes('chatSync.errorLongTermCapacity'));
        assert(shown.includes('chatSync.errorLongTermEvidenceCapacity'));
        assert(shown.includes('long_term_memory_evidence_capacity_exceeded'));
        // A notice is shown as its own text: not as an error, and without its code.
        assert(shown.includes('chatSync.noticeLongTermEvidenceTrimmed{}'));
        assert(!shown.includes('long_term_memory_evidence_trimmed'));
        assert.equal(shown.split('chatSync.errorDetail').length,TRANSPORT?5:4);
        assert(shown.includes('long_term_memory_capacity_exceeded'));
        assert(shown.includes('chatSync.errorLongTermPending'));
        assert.equal(shown.split('chatSync.errorLongTermCapacity').length,2);
        if(TRANSPORT)assert(shown.includes(TRANSPORT));
        assert(!shown.includes('errorUnknown'));
        assert.deepEqual(requests,['/api/chat-sync/status']);
    })().catch(error=>{console.error(error);process.exitCode=1;});
    """.replace('TRANSPORT', json.dumps(transport_error)))


def test_new_role_login_diagnostic_is_visible_before_a_binding_exists():
    run_script(r"""(async()=>{
        const requests=[];
        window.t=(key,values={})=>key+JSON.stringify(values);
        global.fetch=async path=>{
            requests.push(path);
            return{ok:true,json:async()=>({characters:[{displayName:'Neko',characterSyncId:original.characterSyncId,
                syncSetupDiagnostic:'chat_sync_login_required'}]})};
        };
        await window.nekoChatSync.openSettings();
        const shown=body.children[0].querySelectorAll('*').find(node=>node.className==='chat-sync-status').textContent;
        assert(shown.includes('chatSync.loginRequired'));
        assert(shown.includes('chat_sync_login_required'));
        assert(!shown.includes('chatSync.recoveryNotRequired'));
        assert.deepEqual(requests,['/api/chat-sync/status']);
    })().catch(error=>{console.error(error);process.exitCode=1;});
    """)


def test_all_memory_diagnostics_and_login_error_are_visible_together_in_chromium():
    from playwright.sync_api import sync_playwright
    labels = json.loads((ROOT / 'static/locales/en.json').read_text(encoding='utf-8'))['chatSync']
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        page.set_content('<html><body></body></html>')
        page.add_style_tag(path=str(ROOT / 'static/css/chat_sync.css'))
        page.evaluate(r"""labels => {
            window.lanlan_config={lanlan_name:'Neko'};
            window.t=(key,values={})=>(labels[key.replace('chatSync.','')]||key)
                .replace(/\{\{(.*?)\}\}/g,(_,name)=>values[name]);
            window.requests=[];
            window.fetch=async path=>{
                requests.push(path);
                return{ok:true,json:async()=>({characters:[{displayName:'Neko',characterSyncId:'c'.repeat(32),
                    binding:{lastSyncError:'chat_sync_login_required',localMemoryDiagnostics:[
                        'long_term_memory_capacity_exceeded','long_term_memory_incoming_pending']}}]})};
            };
        }""", labels)
        _install_chat_sync(page)
        page.evaluate('nekoChatSync.openSettings()')
        status = page.locator('.chat-sync-status')
        assert status.is_visible()
        shown = status.inner_text()
        for key in ('loginRequired', 'errorLongTermCapacity', 'errorLongTermPending'):
            assert labels[key] in shown
        assert status.evaluate("node=>getComputedStyle(node).whiteSpace") == 'pre-line'
        assert page.evaluate('requests') == ['/api/chat-sync/status']
        assert page.locator('[data-sync-model] button').count() == 0
        # This page has no icon registry yet: the dialog holds placeholders, and a registry
        # that loads after the dialog was built still draws all of them.
        icons = "[...document.querySelectorAll('#chat-sync-dialog svg[data-nk-icon]')].map(s => [s.dataset.nkIcon, s.childElementCount > 0])"
        assert page.evaluate(icons) == [['x', False], ['help', False]]
        page.add_script_tag(path=str(ROOT / 'static/avatar/avatar-ui-icons.js'))
        assert page.evaluate(icons) == [['x', True], ['help', True]]
        assert page.locator('#chat-sync-dialog img').count() == 0
        browser.close()


def _strip_ts_for_browser(ts_source: str) -> str:
    """Strip TypeScript annotations using Node's built-in type stripper."""
    helper = (
        "const { stripTypeScriptTypes } = require('node:module');"
        "process.stdout.write(stripTypeScriptTypes(SOURCE, { mode: 'strip' }));"
    ).replace("SOURCE", json.dumps(ts_source))
    result = run_node_script("node", helper, capture_output=True, timeout=10)
    assert result.returncode == 0, result.stderr
    return result.stdout


@pytest.mark.parametrize('preference_error', [False, True])
@pytest.mark.parametrize('old_type', ['vrm', 'pngtuber'])
@pytest.mark.parametrize('change', ['name', 'switching', 'returned'])
def test_late_candidate_role_change_preserves_the_new_role_model_in_chromium(preference_error, old_type, change):
    from playwright.sync_api import sync_playwright
    source = resolve_migrated_part_path(
        ROOT / 'static/app/app-interpage/bootstrap-resources-and-model-reload.js'
    ).read_text(encoding='utf-8')
    start = source.index(
        'await _waitForLive2DManagerIdle(30000);',
        source.index("initPIXI('live2d-canvas', 'live2d-container')"),
    )
    end = source.index('preparedLive2DModel = null;', start) + len('preparedLive2DModel = null;')
    rollback = source.index('            const canRestoreModelConfig = !normalizedReloadOptions.preservePreviousUntilLoaded')
    rollback_body = source[rollback:source.index('            if (!suppressToast) {', rollback)]
    browser_script = _strip_ts_for_browser(
        'window.commitCandidate=async function(){try{' + source[start:end] +
        '}catch(error){' + rollback_body + 'throw error;}};'
    )
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        page.set_content('<canvas id="live2d-canvas"></canvas>')
        page.evaluate(r"""oldType => {
            window.normalizedReloadOptions={preservePreviousUntilLoaded:true};
            window.currentCharacterName='Neko';
            window.currentSwitchAttempt=1;
            window.appState={isSwitchingCatgirl:false,_switchAttemptCounter:1};
            window.lanlan_config={lanlan_name:'Neko',model_type:'live2d',live3d_sub_type:'',pngtuber:{}};
            window.typeChanged=true;
            window.oldModelType=oldType;
            window.oldLive3dSubType='mmd';
            window.pngRestores=0;
            window.loadPNGTuberAvatar=async()=>{pngRestores++;};
            window.newModelPath='/candidate.model3.json';
            window.preparedLive2DModel={id:'candidate'};
            window.skipIdleRestore=false;
            window.skipPersistentExpressions=false;
            window._waitForLive2DManagerIdle=async()=>{};
            window.loads=[];
            window.live2dManager={
                currentModel:'original-role-model',
                loadUserPreferences:()=>new Promise((resolve,reject)=>{window.preferencesReady={resolve,reject};}),
                loadModel:async(path)=>{loads.push(path);live2dManager.currentModel='candidate';}
            };
        }""", old_type)
        page.add_script_tag(content=browser_script)
        page.evaluate('window.result=commitCandidate().then(()=>"loaded",error=>error.message); void 0')
        page.wait_for_function('!!window.preferencesReady')
        page.evaluate(r"""([failed,change]) => {
            if(change==='switching')window.appState={isSwitchingCatgirl:true};
            else if(change==='returned')window.appState._switchAttemptCounter+=2;
            else lanlan_config.lanlan_name='Other';
            live2dManager.currentModel='new-role-model';
            if(failed)preferencesReady.reject(new Error('preferences unavailable'));
            else preferencesReady.resolve([]);
        }""", [preference_error, change])
        assert page.evaluate('result') == 'model_role_changed'
        assert page.evaluate('loads') == []
        assert page.evaluate('live2dManager.currentModel') == 'new-role-model'
        assert page.evaluate('lanlan_config.model_type') == 'live2d'
        assert page.evaluate('lanlan_config.live3d_sub_type') == ''
        assert page.evaluate('pngRestores') == 0
        browser.close()


def _history_dispatcher_body() -> str:
    # Drive the real ownership fence + table lookup in both browser and PC tests.

    source = read_websocket_js()
    dispatch = _block_after(source, "return function dispatchMessage(event, _thisSocket) {")
    handler = _block_after(source, "chat_sync_history_changed(response) {")
    return "const handlers = {chat_sync_history_changed(response) {" + handler + "}};\n" + dispatch


def test_current_socket_refreshes_recent_memory_without_backfilling_capsule_history():
    """Keep the new recent-memory notification and its socket replacement fence."""
    body = _history_dispatcher_body()
    run_script(r"""
        const calls=[], broadcasts=[], socket={}, S={socket}, _thisSocket=socket;
        window.appInterpage={handleMemoryEdited:async (name,options)=>{calls.push({name,options});}};
        global.BroadcastChannel=class {postMessage(data){broadcasts.push(data);}close(){}};
        window.reactChatWindowHost={getState:()=>({messages:[]}),setMessages(){throw new Error('Capsule history must remain unchanged');}};
        function onmessage(event){BODY}
        const hint={type:'chat_sync_history_changed',characterSyncId:original.characterSyncId,memoryEditedName:'Neko'};
        onmessage({data:JSON.stringify(hint)});
        assert.deepEqual(calls,[{name:'Neko',options:{silent:true}}]);
        assert.deepEqual(broadcasts,[{action:'recent_memory_changed',catgirl_name:'Neko'}]);
        S.socket={};onmessage({data:JSON.stringify(hint)});
        assert.deepEqual(calls,[{name:'Neko',options:{silent:true}}]);
    """.replace("BODY", body))


@pytest.mark.parametrize('silent', [False, True])
@pytest.mark.parametrize('recording', [False, True])
def test_memory_refresh_keeps_context_reset_and_manual_notices(silent, recording):
    """Automatic sync stays quiet while manual edits retain their existing feedback."""
    interpage = resolve_migrated_part_path(
        ROOT / 'static/app/app-interpage/bootstrap-resources-and-model-reload.js'
    )
    run_script(r"""(async()=>{
        const silent=SILENT,recording=RECORDING,toasts=[],sent=[];
        let stopped=0,cleared=0,reconnected=0;
        global.WebSocket={OPEN:1};
        global.setTimeout=callback=>{callback();};
        window.appState={isRecording:recording,isTextSessionActive:true,
            socket:{readyState:1,send:data=>sent.push(JSON.parse(data))}};
        window.stopMicCapture=options=>{assert.deepEqual(options,{normalEnd:false});stopped++;};
        window.clearAudioQueue=async()=>{cleared++;};
        window.showStatusToast=(message,duration)=>toasts.push({message,duration});
        window.nekoSessionControl={startVoice(){reconnected++;return true;}};
        document.getElementById=()=>null;
        const { stripTypeScriptTypes } = require('node:module');
        let interpageJs = stripTypeScriptTypes(fs.readFileSync(INTERPAGE,'utf8'), { mode: 'strip' });
        interpageJs = interpageJs.replace(/^\s*export\s+(?=(?:async\s+)?function\b|const\b|let\b|var\b)/gm, '');
        vm.runInThisContext(interpageJs);
        const rt = createInterpageRuntime();
        initBootstrapResourcesAndModelReload(rt);
        const handler = rt.handleMemoryEdited;
        if(silent)await handler('Neko',{silent:true});
        else await handler('Neko');
        assert.deepEqual(sent,[{action:'end_session'}]);
        assert.equal(window.appState.isTextSessionActive,false);
        assert.equal(cleared,1);
        assert.equal(stopped,recording?1:0);
        assert.equal(reconnected,recording?1:0);
        assert.deepEqual(toasts,silent?[]:[{message:recording?'memory.refreshingContext':'memory.refreshed',
            duration:recording?3000:4000}]);
    })().catch(error=>{console.error(error);process.exitCode=1;});
    """.replace('SILENT', json.dumps(silent)).replace('RECORDING', json.dumps(recording))
        .replace('INTERPAGE', json.dumps(str(interpage))))


def test_pc_pet_ipc_bridge_delivers_hint_without_backfilling_full_chat_history():
    """Keep both PC chat targets and stale-host filtering without replacing bubbles."""

    pc_override = os.environ.get("NEKO_PC_ROOT")
    pc = Path(pc_override).resolve() if pc_override else ROOT.parent / "N.E.K.O.-PC"
    harness = pc / "test/preload-bridge-lifecycle.test.js"
    if not harness.is_file():
        if pc_override:
            pytest.fail(f"NEKO_PC_ROOT is missing {harness.relative_to(pc)}")
        pytest.skip("optional NEKOPC checkout is unavailable")
    source = harness.read_text(encoding="utf-8")
    bridge_helper = ROOT / "tests/helpers/desktop-preload.cjs"
    helpers = "\n".join(
        opener + _block_after(source, opener) + "}"
        for opener in ("function createWindowHarness() {", "function createPetBridgeHarness() {")
    )
    callback = _history_dispatcher_body()
    run_script(r"""
        const {EventEmitter}=require('node:events'), Module=require('node:module'), pc=PC_ROOT;
        const {createPreloadLifecycle}=require(pc+'/src/preload/shared/lifecycle');
        const {desktopBridgePath}=require(BRIDGE_HELPER);
        const {installPetWebSocketBridge}=require(desktopBridgePath(pc,'pet','pet-websocket-bridge.js'));
        const {installChatWebSocketBridge}=require(desktopBridgePath(pc,'chat','chat-websocket-bridge.js'));
        const channels=require(pc+'/src/ipc-channels'), ipcMain=new EventEmitter();
        const originalLoad=Module._load;
        let router;
        try{
            Module._load=function(name){return name==='electron'?{ipcMain}:originalLoad.apply(this,arguments);};
            router=require(pc+'/src/ipc-router');
        }finally{Module._load=originalLoad;}
        HELPERS
        global.CloseEvent=class CloseEvent extends Event{constructor(type,options){super(type);Object.assign(this,options);}};
        const pet=createPetBridgeHarness(), clients=[];
        function client(){
            const page=createWindowHarness(), ipc=new EventEmitter();ipc.send=()=>{};page.WebSocket=pet.RealWebSocket;
            const lifecycle=createPreloadLifecycle(page);
            installChatWebSocketBridge({lifecycle,window:page,ipcRenderer:ipc,WS_PROXY_CHANNELS:channels.WS_PROXY_CHANNELS});
            const proxy=new page.WebSocket('ws://synthetic.test');
            const webContents=new EventEmitter();webContents.isDestroyed=()=>false;
            webContents.send=(name,data)=>ipc.emit(name,{},data);
            const native={isDestroyed:()=>false,isVisible:()=>true,webContents};
            clients.push({lifecycle,proxy});return{proxy,native};
        }
        const compact=client(), full=client(), petContents=new EventEmitter();petContents.isDestroyed=()=>false;
        const windows={pet:{isDestroyed:()=>false,webContents:petContents},chat:compact.native,fullChat:full.native};
        router.setupIPCRouter({getWindows:()=>windows,log:()=>{}});
        pet.ipcRenderer.send=(name,data)=>ipcMain.emit(name,{sender:petContents},data);
        installPetWebSocketBridge({lifecycle:pet.lifecycle,window:pet.window,ipcRenderer:pet.ipcRenderer,channels});
        const S={socket:full.proxy}, _thisSocket=full.proxy, mirrored=[], merged=[];
        full.proxy.onmessage=function(event){CALLBACK};
        compact.proxy.onmessage=event=>mirrored.push(JSON.parse(event.data));
        window.reactChatWindowHost={getState:()=>({messages:[]}),setMessages:messages=>merged.push(messages)};
        global.fetch=async(path)=>({ok:true,json:async()=>path.endsWith('/status')
            ?{characters:[{displayName:'Neko',characterSyncId:original.characterSyncId,binding:{cursor:1}}]}
            :{originals:[original]}});
        (async()=>{
            const socket=new pet.window.WebSocket('ws://synthetic.test');
            socket.readyState=pet.RealWebSocket.OPEN;socket.emit('open');
            const hint={type:'chat_sync_history_changed',characterSyncId:original.characterSyncId};
            socket.emit('message',{data:JSON.stringify(hint)});
            for(let i=0;i<20;i++)await new Promise(resolve=>setImmediate(resolve));
            assert.deepEqual(mirrored,[hint]);assert.equal(merged.length,0);
            new pet.window.WebSocket('ws://synthetic.test');
            socket.emit('message',{data:JSON.stringify(hint)});
            assert.equal(mirrored.length,1);
            full.proxy.close();pet.lifecycle.dispose();clients.forEach(item=>item.lifecycle.dispose());
            assert.equal(full.proxy.readyState,pet.RealWebSocket.CLOSED);
        })().catch(error=>{console.error(error);process.exitCode=1;});
    """.replace("PC_ROOT", json.dumps(str(pc))).replace("BRIDGE_HELPER", json.dumps(str(bridge_helper)))
        .replace("HELPERS", helpers).replace("CALLBACK", callback))


def test_recovery_uses_builtin_service_instead_of_legacy_saved_origin():
    """A legacy saved origin never reaches recovery; the backend owns the built-in service."""
    run_script(r"""(async()=>{
        const uid='c'.repeat(32),requests=[];let needsRecovery=true;
        global.fetch=async(path,options)=>({ok:true,async json(){
            requests.push({path,body:options.body});
            if(path.endsWith('/status'))return {serviceUrl:'https://localhost:8443',
                writerRecoveryRequired:needsRecovery,
                characters:[{displayName:'Neko',characterSyncId:uid,binding:null}]};
            if(path.endsWith('/recovery/preview')){
                needsRecovery=false;
                return {deletions:{count:0}};
            }
            if(path.endsWith('/history'))return {originals:[]};
            throw new Error('Unexpected request '+path);
        }});
        await window.nekoChatSync.openSettings();
        await body.children[0].querySelector('[data-sync-action="recover"]').events.click();
        assert.deepEqual(requests.filter(item=>item.path.endsWith('/recovery/preview')).map(item=>item.body),[undefined]);
        assert.equal(requests.filter(item=>item.path.endsWith('/history/approve')
            || item.path.endsWith('/recovery/deletions/approve')).length,0);
    })().catch(error=>{console.error(error);process.exitCode=1;});
    """)


def test_foreground_wake_coalesces_visibility_and_pageshow_without_manual_sync():
    """Hidden pages stay quiet; returning wakes all roles through the local bridge."""
    run_script(r"""
        (async()=>{
            let wakeCount=0,release;
            const waiting=new Promise(resolve=>release=resolve);
            global.fetch=async(path,options)=>{
                if(path.endsWith('/wake')){
                    assert.equal(options.method,'POST');wakeCount++;await waiting;
                    return {ok:true,json:async()=>({scheduled:true})};
                }
                assert.ok(path.endsWith('/status'),'No manual sync or role-limited network operation');
                return {ok:true,json:async()=>({characters:[]})};
            };
            documentEvents.DOMContentLoaded();
            assert.deepEqual(intervals.map(item=>item.delay),[30000]);
            document.visibilityState='hidden';
            await documentEvents.visibilitychange();
            assert.equal(wakeCount,0);
            document.visibilityState='visible';
            const first=documentEvents.visibilitychange(),second=windowEvents.pageshow();
            assert.equal(wakeCount,1);
            release();await Promise.all([first,second]);
            assert.equal(wakeCount,1);
        })().catch(error=>{console.error(error);process.exitCode=1;});
    """)


@pytest.mark.parametrize("locale", ["en", "es", "ja", "ko", "pt", "ru", "zh-CN", "zh-TW"])
def test_sync_locale_namespace_is_complete(locale):
    """Every supported locale supplies the same feature labels and message placeholders."""
    baseline = json.loads((ROOT / "static/locales/en.json").read_text(encoding="utf-8"))["chatSync"]
    actual = json.loads((ROOT / f"static/locales/{locale}.json").read_text(encoding="utf-8"))["chatSync"]
    assert actual.keys() == baseline.keys()
    assert "{{originals}}" in actual["pending"]
    assert "{{deletions}}" in actual["pending"]
    assert "{{count}}" in actual["recoveryCloudCopiesKept"]


@pytest.mark.parametrize('trigger', ['connect', 'foreground', 'turn_end', 'history_changed',
                                     'poll', 'queue_idle', 'playback', 'voice_end'])
@pytest.mark.parametrize('cleared', [False, True])
def test_capsule_history_is_not_restored_or_reordered_by_sync_events(trigger, cleared):
    run_script(r"""(async()=>{
        const trigger=TRIGGER,requests=[];
        const current=CLEARED?[]:[{id:'live-user',role:'user',createdAt:3,sortKey:0,blocks:[{type:'text',text:'same'}]},
            {id:'live-assistant',role:'assistant',status:'sent',createdAt:1,sortKey:1,
                blocks:[{type:'text',text:'split reply'},{type:'image',url:'local-image'}]}];
        const before=JSON.stringify(current);
        let replacements=0;
        document.visibilityState='visible';
        window.reactChatWindowHost={getState:()=>({messages:current}),
            setMessages(){replacements++;},
            appendMessage(){throw new Error('Sync cannot replay chat bubbles');}};
        global.fetch=async(path,options)=>{
            requests.push(path);
            if(path.endsWith('/wake'))assert.equal(options.method,'POST');
            return {ok:true,json:async()=>({scheduled:true,characters:[{displayName:'Neko',
                characterSyncId:original.characterSyncId,binding:{enabled:true}}],originals:[original]})};
        };
        documentEvents.DOMContentLoaded();
        await new Promise(resolve=>setImmediate(resolve));
        assert.deepEqual(intervals.map(item=>item.delay),[30000]);
        const events={connect:'voice-input-socket-open',turn_end:'neko-assistant-turn-end',
            queue_idle:'neko-realistic-queue-idle',playback:'neko-speech-playback-state',voice_end:'voice-input-lifecycle-changed'};
        if(trigger==='foreground')await Promise.all([documentEvents.visibilitychange(),windowEvents.pageshow()]);
        else if(trigger==='history_changed')await documentEvents['neko:chat-sync-history-changed']();
        else if(trigger==='poll')intervals.forEach(item=>item.callback());
        else await windowEvents[events[trigger]]();
        await new Promise(resolve=>setImmediate(resolve));
        assert.deepEqual(requests,trigger==='foreground'?['/api/chat-sync/wake']:[]);
        assert.equal(replacements,0);
        assert.equal(JSON.stringify(current),before);
    })().catch(error=>{console.error(error);process.exitCode=1;});
    """.replace('TRIGGER', json.dumps(trigger)).replace('CLEARED', json.dumps(cleared)))


@pytest.mark.parametrize('original_id', [None, 'a' * 32])
def test_voice_transcript_uses_the_pre_sync_merge_window(original_id):

    source = read_websocket_source()
    handler = _block_after(source, "user_transcript(response) {")
    run_script(r"""
        const S={isRecording:true,lastVoiceUserMessage:{textContent:'first ',isConnected:true},lastVoiceUserMessageTime:Date.now()};
        const C={VOICE_TRANSCRIPT_MERGE_WINDOW:1000};
        function removeExternalAsrPreview(){}
        function resolveAssistantRequestId(){return '';}
        global.CustomEvent=class {};
        window.dispatchEvent=()=>{};
        window.appendMessage=()=>{throw new Error('A nearby transcript must merge into the existing bubble');};
        function receive(response){HANDLER}
        receive({type:'user_transcript',text:'second',chat_original_id:ORIGINAL_ID});
        assert.equal(S.lastVoiceUserMessage.textContent,'first second');
    """.replace('HANDLER', handler).replace('ORIGINAL_ID', json.dumps(original_id)))


def test_both_served_pages_keep_sync_controls_without_a_header_control():
    """Both chat entrypoints retain account controls and foreground wake."""
    for name in ("index", "chat"):
        html = expand_init_domains((ROOT / f"templates/{name}.html").read_text(encoding="utf-8"))
        assert 'id="chatSyncButton"' not in html
        assert 'id="react-chat-window-root"' in html
        assert 'data-init-domain="app-chat-sync"' in html


@pytest.mark.parametrize("kind", ["chat", "profile"])
def test_sync_dialogs_accept_pointer_input_without_releasing_chat_passthrough(kind):
    """Real CSS inheritance must allow modal clicks while chat/tutorial gates stay intact."""
    from playwright.sync_api import sync_playwright

    template = (ROOT / ("templates/chat.html" if kind == "chat" else "templates/character_card_manager.html")).read_text(encoding="utf-8")
    stylesheets = re.findall(r'<link rel="stylesheet" href="([^"?]+)', template)
    # static/react/ is a gitignored vite output that unit jobs never build. Its
    # chat rules come from the ordered local stylesheets. Expand them here so
    # this click check also runs in clean CI (KaTeX carries no pointer gates).
    react_source = read_chat_styles()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            # This disposable page never reaches the running backend or user data.
            page.route("**/*", lambda route: route.abort())
            page.set_content(('<body class="electron-chat-window subtitle-web-host yui-guide-chat-buttons-disabled">' if kind == 'chat' else '<body>') +
                             '<div id="react-chat-window-shell"><button id="tutorial-control">Tutorial</button></div></body>')
            for href in stylesheets:
                built = ROOT / href.lstrip("/")
                if href.startswith("/static/react/") and not built.is_file():
                    page.add_style_tag(content=react_source)
                else:
                    page.add_style_tag(path=str(built))
            page.add_style_tag(path=str(ROOT / "static/css/chat_sync.css"))
            for css in re.findall(r"<style>(.*?)</style>", template, re.DOTALL):
                page.add_style_tag(content=css)
            page.evaluate("""() => {
                window.t = key => key;
                window.setInterval = () => 1;
                window.lanlan_config = {lanlan_name: 'Synthetic'};
                window.fetchCalls = [];
                window.fetch = async path => {
                    window.fetchCalls.push(path);
                    return {ok: true, json: async () => path.endsWith('/history') ? {originals: []} : {
                        serviceUrl: 'https://sync.test', characters: [{displayName: 'Synthetic',
                        characterSyncId: 'a'.repeat(32), binding: {enabled: true, pendingOriginals: 0, pendingDeletions: 0}}]}};
                };
            }""")
            if kind == "chat":
                _install_chat_sync(page)
                page.evaluate("async () => await window.nekoChatSync.openSettings()")
                modal = page.locator("#chat-sync-dialog")
            else:
                assert 'data-init-domain="app-character-profile-sync"' in expand_init_domains(template)
                _install_chat_sync(page, "app-character-profile-sync")
                page.evaluate("""async () => {
                    const profile = {schemaVersion: 1, name: 'Synthetic', nickname: '', systemPrompt: '', fields: [], persona: null};
                    await window.nekoCharacterProfileSync.review('a'.repeat(32), {local: profile, head: profile,
                        local_hash: 'b'.repeat(64), head_revision: 1, conflict: true, renameRequired: false});
                }""")
                modal = page.locator("dialog")
            assert page.locator("body").evaluate("node => getComputedStyle(node).pointerEvents") == ("none" if kind == "chat" else "auto")
            assert page.locator("#tutorial-control").evaluate("node => getComputedStyle(node).pointerEvents") == ("none" if kind == "chat" else "auto")
            assert modal.locator("button").evaluate_all(
                "nodes => nodes.every(node => getComputedStyle(node).pointerEvents === 'auto')"
            )
            if kind == "chat":
                assert modal.locator('[data-sync-action]').count() == 1
                assert modal.locator('[data-sync-action="recover"]').is_disabled()
                assert modal.locator('input, summary').count() == 0
                modal.get_by_role("button", name="chatSync.close", exact=True).click()
            else:
                modal.locator('[data-profile-choice="close"]').click()
            assert page.locator("dialog[open]").count() == 0
        finally:
            browser.close()


@pytest.mark.parametrize("change", ["closed", "role", "uid"])
def test_recovery_ignores_late_results_after_its_dialog_context_changes(change):
    """An old recovery result cannot report its outcome for a newly opened character."""
    run_script(r"""(async()=>{
        const uid='c'.repeat(32),requests=[],prompts=[];let release,changed=false;
        window.confirm=message=>{prompts.push(message);return true;};
        global.fetch=async(path,options)=>({ok:true,async json(){
            requests.push({path,body:options.body});
            if(path.endsWith('/status'))return {writerRecoveryRequired:true,characters:[{
                displayName:changed&&CHANGE==='role'?'Other':'Neko',
                characterSyncId:changed&&CHANGE==='uid'?'d'.repeat(32):uid,binding:null}]};
            if(path.endsWith('/recovery/preview'))return await new Promise(resolve=>{release=resolve;});
            throw new Error('Unexpected request '+path);
        }});
        await window.nekoChatSync.openSettings();
        const modal=body.children[0],recover=modal.querySelector('[data-sync-action="recover"]');
        const pending=recover.events.click();
        await new Promise(resolve=>setImmediate(resolve));
        await recover.events.click();
        assert.equal(requests.filter(item=>item.path.endsWith('/recovery/preview')).length,1);
        changed=true;
        if(CHANGE==='closed')modal.close();
        else if(CHANGE==='role')await window.nekoChatSync.openSettings('Other');
        release({deletions:{count:1}});
        await pending;
        const shown=modal.querySelectorAll('*').find(node=>node.className==='chat-sync-status').textContent;
        assert(!shown.includes('recoveryChecked')&&!shown.includes('recoveryCloudCopiesKept'),shown);
        assert.deepEqual(prompts,[]);
        assert.equal(requests.filter(item=>item.path.endsWith('/recovery/deletions/approve')
            ||item.path.endsWith('/history/approve')).length,0);
    })().catch(error=>{console.error(error);process.exitCode=1;});
    """.replace('CHANGE', json.dumps(change)))


@pytest.mark.parametrize("theme,language,width,needs_recovery", [
    ("light", "zh-CN", 375, True), ("dark", "zh-CN", 1280, True), ("dark", "ru", 375, True), ("light", "ru", 375, False),
])
def test_recovery_panel_tooltip_is_accessible_and_fits_the_viewport(theme, language, width, needs_recovery):
    """Mouse and keyboard help stay next to the recovery button; both leave when nothing needs recovery."""
    from playwright.sync_api import sync_playwright

    labels = json.loads((ROOT / "static/locales" / (language + ".json")).read_text(encoding="utf-8"))["chatSync"]
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": width, "height": 700})
            page.route("**/*", lambda route: route.abort())
            page.set_content('<html data-theme="' + theme + '"><body></body></html>')
            # Every page that opens this dialog loads neko-ui.css first; it sizes the registry icons.
            page.add_style_tag(path=str(ROOT / "static/css/neko-ui.css"))
            page.add_style_tag(path=str(ROOT / "static/css/chat_sync.css"))
            page.evaluate("""({labels,needsRecovery})=>{
                window.t=key=>labels[key.replace('chatSync.','')];
                window.setInterval=()=>1;window.lanlan_config={lanlan_name:'Synthetic'};
                window.fetch=async()=>({ok:true,json:async()=>({writerRecoveryRequired:needsRecovery,
                    characters:[{displayName:'Synthetic',characterSyncId:'c'.repeat(32),binding:null}]})});
            }""", {"labels": labels, "needsRecovery": needs_recovery})
            _install_chat_sync(page)
            page.evaluate("async()=>await window.nekoChatSync.openSettings()")
            modal = page.locator('#chat-sync-dialog')
            assert modal.locator('[data-sync-action]').evaluate_all("nodes=>nodes.map(node=>node.dataset.syncAction)") == ['recover']
            assert modal.locator('[data-sync-action="recover"]').is_enabled() == needs_recovery
            assert modal.locator('details, [data-history-action]').count() == 0
            help_button = modal.get_by_role('button', name=labels['recoverWriterHelp'], exact=True)
            tooltip = modal.get_by_role('tooltip', include_hidden=True)
            assert not tooltip.is_visible()
            if needs_recovery:
                help_button.hover()
                assert tooltip.is_visible()
                page.mouse.move(0, 0)
                help_button.focus()
                assert tooltip.is_visible()
                assert help_button.get_attribute('aria-describedby') == tooltip.get_attribute('id')
                bounds = tooltip.bounding_box()
                assert bounds['x'] >= 0 and bounds['x'] + bounds['width'] <= width
                assert bounds['y'] >= 0 and bounds['y'] + bounds['height'] <= 700
            else:
                assert not modal.locator('.chat-sync-recovery-row').is_visible()
            assert modal.bounding_box()['width'] <= width - 32
            modal.get_by_role('button', name=labels['close'], exact=True).click()
            assert page.locator('dialog[open]').count() == 0
        finally:
            browser.close()


@pytest.mark.parametrize("kept", [0, 2])
def test_writer_recovery_reports_kept_deletions_without_prompting_or_history_controls(kept):
    """Recovery shows its result without a confirmation dialog, an approval request or history controls."""
    from playwright.sync_api import sync_playwright

    labels = json.loads((ROOT / "static/locales/en.json").read_text(encoding="utf-8"))["chatSync"]
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            page.route("**/*", lambda route: route.abort())
            page.set_content('<body></body>')
            page.add_style_tag(path=str(ROOT / "static/css/chat_sync.css"))
            page.evaluate("""({labels, kept}) => {
                window.t = (key, values = {}) => labels[key.replace('chatSync.', '')]
                    .replace(/{{(.*?)}}/g, (_, name) => values[name]);
                window.setInterval = () => 1;
                window.lanlan_config = {lanlan_name: 'Synthetic'};
                window.requests = []; window.needsRecovery = true;
                window.fetch = async (path, options) => {
                    window.requests.push({path, body: options.body});
                    return {ok: true, json: async () => {
                        if (path.endsWith('/status')) return {serviceUrl: 'https://localhost:8443',
                            writerRecoveryRequired: window.needsRecovery, characters: [{displayName: 'Synthetic',
                            characterSyncId: 'c'.repeat(32), binding: {enabled: !window.needsRecovery,
                                ownerId: 'owner', bindingId: 'binding', generation: 1}}]};
                        if (path.endsWith('/recovery/preview')) {
                            window.needsRecovery = false;
                            return {deletions: {count: kept}};
                        }
                        if (path.endsWith('/history')) return {originals: []};
                        throw new Error('Unexpected request: ' + path);
                    }};
                };
            }""", {"labels": labels, "kept": kept})
            _install_chat_sync(page)
            page.evaluate("async () => await window.nekoChatSync.openSettings()")
            modal = page.locator("#chat-sync-dialog")
            assert modal.locator('[data-sync-action]').count() == 1
            assert modal.locator('[data-sync-action="recover"]').is_enabled()
            assert modal.locator('[data-history-action], details').count() == 0
            assert page.evaluate("window.requests.every(item => item.body === undefined)")
            dialogs = []

            def record(dialog):
                dialogs.append(dialog.message)
                dialog.dismiss()

            page.on("dialog", record)
            modal.get_by_role("button", name=labels["recoverWriter"], exact=True).click()
            modal.get_by_role("status").filter(has_text=labels["recoveryChecked"]).wait_for()
            expected = labels["recoveryChecked"]
            if kept:
                expected += "\n" + labels["recoveryCloudCopiesKept"].replace("{{count}}", str(kept))
            assert modal.get_by_role("status").text_content() == expected
            # The stylesheet keeps each status sentence on its own rendered line.
            assert modal.get_by_role("status").inner_text() == expected
            assert dialogs == []
            assert page.evaluate("window.requests.filter(item => item.path.endsWith('/recovery/preview')).map(item => item.body === undefined)") == [True]
            assert page.evaluate("window.requests.some(item => item.path.endsWith('/approve'))") is False
            assert page.evaluate("window.requests.some(item => ['/history/approve','/sync-choice','/enable','/sync'].some(suffix => item.path.endsWith(suffix)))") is False
            assert modal.locator('[data-sync-action="recover"]').is_disabled()
        finally:
            browser.close()


@pytest.mark.parametrize('busy', ['text', 'queue', 'audio'])
def test_received_memory_refresh_waits_for_existing_turn_and_playback(busy):
    run_script(r"""(async()=>{
        let refreshed=0;
        window.appState={assistantTurnId:'turn',assistantTurnCompletedId:'turn'};
        window.appInterpage={handleMemoryEdited:async(name,options)=>{
            assert.equal(name,'Neko');assert.equal(options.silent,true);refreshed++;
        }};
        window.reactChatWindowHost={getState:()=>({messages:[]})};
        if(BUSY==='text')window.appState.assistantTurnAwaitingBubble=true;
        if(BUSY==='queue')window._isProcessingRealisticQueue=true;
        if(BUSY==='audio')window.NekoSpeechPlaybackState={active:true};
        window.nekoChatSync.requestMemoryRefresh('Neko');
        assert.equal(refreshed,0);
        windowEvents['neko-assistant-turn-end']();
        assert.equal(refreshed,0);
        window.appState.assistantTurnAwaitingBubble=false;
        window._isProcessingRealisticQueue=false;
        window.NekoSpeechPlaybackState={active:false};
        windowEvents[BUSY==='audio'?'neko-speech-playback-state':'neko-realistic-queue-idle']();
        await new Promise(resolve=>setImmediate(resolve));
        assert.equal(refreshed,1);
        window.nekoChatSync.requestMemoryRefresh('Other');
        assert.equal(refreshed,1);
    })().catch(error=>{console.error(error);process.exitCode=1;});
    """.replace('BUSY', json.dumps(busy)))


@pytest.mark.parametrize('busy', ['isRecording', 'voiceChatActive', 'voiceStartPending', 'isMicStarting'])
def test_received_memory_refresh_waits_for_the_voice_session_to_end(busy):
    run_script(r"""(async()=>{
        let refreshed=0;
        window.appState={userRecentSpeechTime:Date.now()-800};
        if(BUSY==='isMicStarting')window.isMicStarting=true;
        else window.appState[BUSY]=true;
        window.reactChatWindowHost={getState:()=>({messages:[]})};
        window.appInterpage={handleMemoryEdited:async()=>{refreshed++;}};
        window.nekoChatSync.requestMemoryRefresh('Neko');
        window.nekoChatSync.requestMemoryRefresh('Neko');
        windowEvents['voice-input-lifecycle-changed']();
        assert.equal(refreshed,0);
        window.isMicStarting=false;
        window.appState.isRecording=false;
        window.appState.voiceChatActive=false;
        window.appState.voiceStartPending=false;
        windowEvents['voice-input-lifecycle-changed']();
        await new Promise(resolve=>setImmediate(resolve));
        assert.equal(refreshed,1);
    })().catch(error=>{console.error(error);process.exitCode=1;});
    """.replace('BUSY', json.dumps(busy)))


def test_installation_recovery_runs_without_local_character_and_guards_late_role():
    """Installation quarantine remains recoverable even when no local character exists."""
    run_script(r"""(async()=>{
        window.t=(key,values={})=>key+JSON.stringify(values);
        let quarantined=true, characters=[];
        const requests=[];
        global.fetch=async(path,options)=>{
            requests.push({path,method:options?.method||'GET',body:options?.body});
            if(path.endsWith('/status')){
                return{ok:true,json:async()=>({writerRecoveryRequired:quarantined,characters})};
            }
            if(path==='/api/chat-sync/recovery/preview'){
                assert.equal(options.method,'POST');
                assert.equal(options.body,undefined);
                quarantined=false;
                return{ok:true,json:async()=>({deletions:{count:0}})};
            }
            throw new Error('Unexpected path '+path);
        };
        await window.nekoChatSync.openSettings();
        const modal=body.children[0];
        const recover=modal.querySelector('[data-sync-action="recover"]');
        const footer=modal.children.find(node=>String(node.className||'').includes('chat-sync-recovery-row'));
        const shown=()=>modal.children.find(node=>node.className==='chat-sync-status').textContent;
        assert.equal(recover.disabled,false);
        assert.equal(footer.hidden,false);
        assert(shown().includes('chatSync.writerRecoveryRequired'));

        await recover.events.click();
        assert.equal(requests.filter(r=>r.path==='/api/chat-sync/recovery/preview').length,1);
        assert.equal(recover.disabled,true);
        assert.equal(footer.hidden,true);
        assert(shown().includes('chatSync.recoveryChecked'));

        // If a local character appears during pre-flight refresh, abort installation-only recovery
        // so the next click runs the full per-character recovery route instead.
        modal.close();
        quarantined=true;
        characters=[];
        requests.length=0;
        await window.nekoChatSync.openSettings();
        assert.equal(recover.disabled,false);
        characters=[{displayName:'Neko',characterSyncId:original.characterSyncId,binding:null}];
        await recover.events.click();
        assert.equal(requests.filter(r=>r.path.endsWith('/recovery/preview')).length,0);
        assert.equal(recover.disabled,false);
    })().catch(error=>{console.error(error);process.exitCode=1;});
    """)
