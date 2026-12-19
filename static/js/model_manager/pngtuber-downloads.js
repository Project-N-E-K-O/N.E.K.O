/* Optional models install separately; selection is always an explicit user action. */
(function (root) {
    'use strict';
    function tr(key, fallback, params = {}) {
        const token = 'live2d.pngtuberDownload.' + key;
        const translated = typeof root.t === 'function' ? root.t(token, params) : null;
        return translated && translated !== token ? translated
            : fallback.replace(/{{([^{}]+)}}/g, (_, name) => String(params[name] ?? ''));
    }
    const states = () => ({idle:tr('idle','未下载'), downloading:tr('downloading','下载中'),
        verifying:tr('verifying','校验中'), installing:tr('installing','安装中'),
        cancelling:tr('cancelling','正在取消'), cancelled:tr('cancelled','已取消'),
        failed:tr('failed','下载失败，可重试'), complete:tr('installed','已安装')});
    const working = model => ['downloading','verifying','installing','cancelling'].includes(model.state);
    root.createPNGTuberDownloadPanel = function ({document, request, onInstalled, setTimer, clearTimer, onUpdate = () => {}}) {
        const panel = document.getElementById('pngtuber-optional-models');
        if (!panel) return null;
        let timer = null, closed = false, busy = false, rerun = false, failures = 0, statusFailure = null;
        const notified = new Set(), rows = new Map();
        const statusError = document.createElement('p');statusError.hidden=true;
        panel.replaceChildren();
        function update(view, model) {
            view.model = model;
            if (!model.installed) { view.listRefreshFailed = false;view.listRefreshError = ''; }
            if ((model.state === 'complete' && model.installed)
                || (view.operationErrorAction === 'cancel' && model.state === 'cancelled' && !model.error)) {
                view.operationError = '';view.operationErrorAction = null;
            }
            const size = (model.download_size / 1048576).toFixed(1);
            let status = model.installed ? tr('installed','已安装') : states()[model.state] || model.state;
            if (!model.published && !model.installed) status = tr('unpublished','资源待发布');
            if (working(model) && model.total) status += ` ${Math.min(100, Math.floor(model.received / model.total * 100))}%`;
            view.label.textContent = tr('modelLabel','{{name}} · {{size}} MiB · {{status}}',{name:model.name,size,status});
            view.button.textContent = view.listRefreshFailed ? tr('retryLoad','重试加载') : working(model) ? tr('cancelDownload','取消下载') : model.installed ? tr('installed','已安装') : model.state === 'failed' ? tr('retryDownload','重试下载') : tr('download','下载模型');
            view.button.disabled = view.pending || (model.installed && !view.listRefreshFailed) || (!model.published && !model.installed) || ['installing','cancelling'].includes(model.state);
            view.error.textContent = model.error || view.listRefreshError || (view.listRefreshFailed ? tr('listRefreshFailed','模型已安装，列表加载失败，请重试加载') : '') || view.operationError || '';
            view.error.hidden = !view.error.textContent;
        }
        function createRow(model) {
            const row = document.createElement('div');
            row.style.cssText='display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:8px 0';
            const label = document.createElement('span'), button = document.createElement('button'), error = document.createElement('p');
            button.type='button';button.className='btn';
            row.appendChild(label);row.appendChild(button);row.appendChild(error);panel.appendChild(row);
            const view = {row,label,button,error,model,pending:false,operationError:''};
            view.act = async () => {
                if (closed || view.pending || button.disabled) return;
                if (view.listRefreshFailed) { await notifyInstalled(view);return; }
                const action = working(view.model) ? 'cancel' : 'download';
                view.pending=true;view.operationError='';update(view,view.model);publish();
                try {
                    const data = await request(`/api/model/pngtuber/optional/${encodeURIComponent(view.model.id)}/${action}`, {method:'POST'});
                    if (data.success === false) throw Error(data.error || tr('operationFailed','操作失败'));
                    if(data.model)update(view,data.model);
                    else if(action==='cancel')update(view,{...view.model,state:'cancelling'});
                } catch (error) { view.operationError=error.message;view.operationErrorAction=action; }
                finally { view.pending=false;if(!closed){update(view,view.model);publish();schedule();} }
            };
            button.addEventListener('click',view.act);
            return view;
        }
        async function notifyInstalled(view) {
            view.pending = true;view.listRefreshFailed = false;view.listRefreshError = '';view.operationError = '';
            update(view, view.model);publish();
            let loaded = false;
            try { loaded = await onInstalled(view.model.id); }
            catch (error) { view.listRefreshError = error.message; }
            finally {
                view.pending = false;
                if (!closed && view.model.installed) {
                    if (loaded !== false && loaded !== 'deferred') notified.add(view.model.id);
                    else if (loaded !== 'deferred') {
                        view.listRefreshFailed = true;
                    }
                    update(view, view.model);publish();
                }
            }
        }
        async function refresh() {
            if (closed) return;
            if (busy) {rerun=true;return;}
            if (timer !== null) {clearTimer(timer);timer=null;}
            busy=true;
            try {
                const result = await request('/api/model/pngtuber/optional');
                if (closed) return;
                failures=0;statusFailure=null;statusError.textContent='';statusError.hidden=true;
                const present=new Set();let active=false;
                for (const model of result.models || []) {
                    present.add(model.id);
                    let view=rows.get(model.id);
                    if(!view){view=createRow(model);rows.set(model.id,view);}
                    update(view,model);active ||= working(model);
                    if(!model.installed){notified.delete(model.id);view.listRefreshFailed=false;}
                    publish();
                    if(model.installed && !working(model) && !notified.has(model.id) && !view.listRefreshFailed) {
                        await notifyInstalled(view);
                        if(closed)return;
                    }
                }
                for(const [id,view] of rows)if(!present.has(id)){view.row.remove();rows.delete(id);notified.delete(id);}
                publish();
                if(active)schedule();
            } catch (error) {
                if(closed)return;
                statusFailure=error.message;renderStatusError();
                if(!statusError.parentNode)panel.appendChild(statusError);
                publish();
                schedule(Math.min(8000,500*2**Math.min(failures++,4)));
            } finally {
                busy=false;
                if(rerun){rerun=false;schedule(0);}
            }
        }
        function renderStatusError() {
            statusError.hidden=statusFailure === null;
            statusError.textContent=statusFailure === null ? '' : tr('statusUnavailable','可选模型暂时无法加载，正在重试：{{error}}',{error:statusFailure});
        }
        function refreshLabels() {
            if(closed)return;
            for(const view of rows.values())update(view,view.model);
            renderStatusError();publish();
        }
        function publish() {
            onUpdate([...rows.values()].map(view=>view.model), {
                error:statusError.hidden?'':statusError.textContent,
                operationErrors:new Map([...rows].map(([id,view])=>[id,view.error.textContent])),
                pending:new Set([...rows].filter(([,view])=>view.pending).map(([id])=>id)),
                refreshFailed:new Set([...rows].filter(([,view])=>view.listRefreshFailed).map(([id])=>id))
            });
        }
        function schedule(delay=500) {
            if(timer!==null)clearTimer(timer);
            timer=null;
            if(!closed)timer=setTimer(()=>{timer=null;void refresh();},delay);
        }
        function acknowledgeLoaded(ids) {
            let changed = false;
            for (const id of ids) {
                const view = rows.get(id);
                if (!view?.model.installed || view.pending) continue;
                notified.add(id);
                if (!view.listRefreshFailed) continue;
                view.listRefreshFailed = false;view.listRefreshError = '';
                update(view,view.model);changed = true;
            }
            if (changed) publish();
        }
        void refresh();
        return {refresh,refreshLabels,acknowledgeLoaded,performAction:id=>rows.get(id)?.act(),destroy(){closed=true;rerun=false;if(timer!==null)clearTimer(timer);timer=null;}};
    };
    root.createPNGTuberResourceSelector = function ({document, performAction, notify, onReady = () => {}}) {
        const select=document.getElementById('model-select'),type=document.getElementById('model-type-select');
        const button=document.getElementById('pngtuber-resource-action'),message=document.getElementById('pngtuber-resource-status');
        const picker=document.getElementById('pngtuber-model-picker'),text=document.getElementById('live2d-model-select-text');
        if(!select?.options || !button || !message || !picker || !text)return null;
        let models=[],details={error:'',operationErrors:new Map(),pending:new Set()},customHeader=false,modelListConfirmed=false;
        const size=model=>(model.download_size/1048576).toFixed(1);
        const selected=()=>select.options[select.selectedIndex];
        function clearAssociation(option) {
            option.textContent=option.dataset.builtinVariantName
                ?tr('builtinVariant','{{name}}（内置版）',{name:option.dataset.builtinVariantName})
                :option.dataset.optionalLocalName??option.dataset.optionalName??option.textContent;
            delete option.dataset.optionalId;delete option.dataset.optionalReady;delete option.dataset.optionalUnavailable;delete option.dataset.optionalName;delete option.dataset.optionalLocalName;
        }
        function state(model,option) {
            if(details.pending.has(model.id)&&!working(model))return 'downloading';
            if(working(model))return model.state;
            if(details.pending.has(model.id))return 'downloading';
            if(model.installed)return option?.dataset.optionalReady==='true'?'installed':details.refreshFailed?.has(model.id)?'reload':'verifying';
            return 'download';
        }
        function caption(model,mode) {
            if(mode==='installed')return '';
            if(mode==='reload')return tr('reloadInstalled','已安装，重试加载');
            if(mode==='downloading')return tr('downloadProgress','下载中 {{percent}}%',{percent:model.total?Math.min(100,Math.floor(model.received/model.total*100)):0});
            if(mode==='verifying')return tr('verifying','校验中');
            if(mode==='installing')return tr('installing','安装中');
            if(mode==='cancelling')return tr('cancelling','取消中');
            return tr('downloadRequired','{{size}} MB · 需下载',{size:size(model)});
        }
        function paintSelection() {
            const option=selected();const model=type?.value==='pngtuber'?models.find(row=>row.id===option?.dataset.optionalId):null;
            button.hidden=!model;picker.classList.toggle('has-optional-resource',Boolean(model));
            if(!model){
                if(customHeader){text.classList.remove('pngtuber-resource-pending');text.classList.add('round-stroke-text');text.textContent=option?.textContent||tr('selectModel','选择模型');text.setAttribute('data-text',text.textContent);customHeader=false;}
                message.textContent=type?.value==='pngtuber'?details.error||'':'';message.hidden=!message.textContent;return;
            }
            const mode=state(model,option),hint=caption(model,mode);
            button.hidden=mode==='installed';picker.classList.toggle('has-optional-resource',!button.hidden);
            const name=option.dataset.optionalName||model.name;
            const label=hint?tr('modelWithStatus','{{name}}（{{status}}）',{name,status:hint}):name;
            text.classList.add('round-stroke-text');text.classList.toggle('pngtuber-resource-pending',Boolean(hint));
            text.textContent=label;text.setAttribute('data-text',label);customHeader=true;
            const header=document.getElementById('live2d-model-select-btn');header.title=option.textContent;header.setAttribute('aria-label',option.textContent);
            const busy=['downloading','verifying','installing','cancelling'].includes(mode);
            button.dataset.mode=busy?'busy':mode;button.setAttribute('aria-busy',String(busy));
            const title=mode==='reload'?tr('retryLoad','重试加载'):mode==='installed'?tr('installed','已安装'):mode==='downloading'?tr('downloadCancel','下载中，点击取消下载'):mode==='cancelling'?tr('cancelling','正在取消'):busy?tr('verifyingInstall','正在校验安装模型'):tr('download','下载模型');
            button.removeAttribute('data-i18n-aria');
            button.title=title;button.setAttribute('aria-label',title);
            button.disabled=mode==='installed'||(busy&&mode!=='downloading')||details.pending.has(model.id)||(mode==='download'&&!model.published);
            // 下载中换成登记表的 spinner（样式表让它转），平时是 download
            const icon=button.querySelector('.mm-resource-icon');const iconName=busy?'spinner':'download';
            if(icon&&root.NekoIcons&&icon.getAttribute('data-nk-icon')!==iconName)root.NekoIcons.set(icon,iconName);
            message.textContent=model.error||details.operationErrors.get(model.id)||details.error||'';message.hidden=!message.textContent;
        }
        function syncOptions({notifyChange=true,acknowledgeLoaded=false}={}) {
            if(type?.value!=='pngtuber'){paintSelection();return;}
            if(acknowledgeLoaded)modelListConfirmed=true;
            const old=selected(),oldValue=select.value;
            const ids = new Set(models.map(model=>model.id));
            for (const option of Array.from(select.options)) {
                if(option.dataset.builtinVariantName)option.textContent=tr('builtinVariant','{{name}}（内置版）',{name:option.dataset.builtinVariantName});
                const id = option.dataset.optionalId;
                if (!id || ids.has(id)) continue;
                if (option.value === `optional:${id}`) option.remove();
                else {
                    clearAssociation(option);
                }
            }
            if (old && !Array.from(select.options).includes(old)) {
                select.value = Array.from(select.options).find(option=>option.dataset.optionalUnavailable!=='true')?.value || '';
            }
            for(const model of models){
                const options=Array.from(select.options);
                const verified=Boolean(model.installed);
                const sameFolder=option=>option.getAttribute('data-folder')===model.installed_folder;
                const real=verified?(options.find(option=>sameFolder(option)&&(!model.installed_location||option.getAttribute('data-location')===model.installed_location))
                    || options.find(option=>sameFolder(option)&&!option.getAttribute('data-location'))):null;
                for(const previous of options)if(previous!==real&&previous.value!==`optional:${model.id}`&&previous.dataset.optionalId===model.id)clearAssociation(previous);
                // Local packages remain independent; only a synthetic entry is unavailable.
                let option=real||options.find(option=>option.value===`optional:${model.id}`);
                if(!option){option=document.createElement('option');option.value=`optional:${model.id}`;option.setAttribute('data-model-type','pngtuber');option.setAttribute('data-pngtuber','{}');select.appendChild(option);}
                const ready=Boolean(model.installed&&real);
                if(real&&option.dataset.optionalLocalName===undefined)option.dataset.optionalLocalName=option.textContent;
                const name=option.dataset.builtinVariantName?tr('builtinVariant','{{name}}（内置版）',{name:option.dataset.builtinVariantName}):model.name;
                option.dataset.optionalName=name;
                option.dataset.optionalId=model.id;option.dataset.optionalReady=String(ready);option.dataset.optionalUnavailable=String(!ready);
                const mode=state(model,option),hint=caption(model,mode);
                option.textContent=hint?tr('modelWithStatus','{{name}}（{{status}}）',{name,status:hint}):name;
                for(const duplicate of options){
                    if(duplicate===option)continue;
                    if(duplicate.value===`optional:${model.id}`)duplicate.remove();
                }
                if(ready&&oldValue===`optional:${model.id}`)select.value=option.value;
            }
            if(modelListConfirmed)onReady(Array.from(select.options).filter(option=>option.dataset.optionalReady==='true'
                && (acknowledgeLoaded || !details.refreshFailed?.has(option.dataset.optionalId))).map(option=>option.dataset.optionalId));
            if(notifyChange)notify();
            paintSelection();
        }
        button.addEventListener('click',async()=>{
            const option=selected(),model=models.find(row=>row.id===option?.dataset.optionalId);
            if(!model||button.disabled||state(model,option)==='installed')return;
            await performAction(model.id);
        });
        select.addEventListener('change',paintSelection);
        return {setModels(rows,extra){models=rows;details=extra;syncOptions();},syncOptions,paintSelection};
    };
    if(root.document)root.addEventListener('DOMContentLoaded',()=>{
        const panel=root.document.getElementById('pngtuber-optional-models'),type=root.document.getElementById('model-type-select');
        if(!panel)return;
        panel.hidden=true;
        let controller=null;
        const selector=root.createPNGTuberResourceSelector({document:root.document,
            performAction:id=>controller?.performAction(id),
            onReady:ids=>controller?.acknowledgeLoaded(ids),
            notify:()=>root.refreshOptionalPNGTuberDropdown?.()});
        root.pngtuberOptionalSelector=selector;
        const mount=()=>root.createPNGTuberDownloadPanel({document:root.document,
            request:(...args)=>root.requestOptionalPNGTuber(...args),
            onInstalled:modelId=>new Promise(resolve=>root.dispatchEvent(new CustomEvent('pngtuber-optional-installed',{detail:{modelId,complete:resolve}}))),
            onUpdate:(rows,extra)=>selector?.setModels(rows,extra),
            setTimer:root.setTimeout.bind(root),clearTimer:root.clearTimeout.bind(root)});
        const refresh=()=>{selector?.syncOptions();if(type?.value==='pngtuber')void controller?.refresh();};
        let active=true;
        const mountWhenReady=()=>{
            if(active && !controller && root.pngtuberOptionalInstallReady)controller=mount();
        };
        type?.addEventListener('change',refresh);
        root.addEventListener('pngtuber-optional-ready',mountWhenReady);mountWhenReady();
        root.addEventListener('pngtuber-optional-refresh',refresh);
        root.addEventListener('localechange',()=>{controller?.refreshLabels();selector?.syncOptions();});
        root.addEventListener('pagehide',()=>{active=false;controller?.destroy();controller=null;});
        root.addEventListener('pageshow',event=>{if(event.persisted){active=true;mountWhenReady();refresh();}});
    });
})(typeof window !== 'undefined' ? window : globalThis);
