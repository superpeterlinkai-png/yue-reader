import {languageOptions} from './translation.js';

const endpoint = '/api/translation-settings';
export function createTranslationConfig({api,esc,currentDoc,toast}) {
  async function settings(section) {
    section.textContent = '正在读取设置…';
    try {
      const value = await api(endpoint); if (!section.isConnected) return;
      section.innerHTML = '<form class="tx-settings"><label class="tx-field">翻译引擎<select name="provider">'+
        '<option value="local">本地离线模型</option><option value="custom">自定义兼容 API</option>'+
        '<option value="mymemory">MyMemory 在线翻译</option></select></label>'+
        '<div data-fields="local"><div class="tx-model"><strong>本机模型</strong><span data-model></span><div data-status></div></div>'+
        '<details class="tx-advanced"><summary>更换模型</summary><label class="tx-field">GGUF 模型的完整文件路径'+
        '<input name="local_model_path" spellcheck="false" placeholder="留空使用内置模型"></label>'+
        '<button type="button" class="button small tx-reset">使用内置模型</button></details></div>'+
        '<div data-fields="custom"><p class="tx-msg">启用后，原文将发送到指定接口。</p>'+
        '<label class="tx-field">API 根地址<input name="api_base" type="url" placeholder="https://服务地址/v1" spellcheck="false"></label>'+
        '<label class="tx-field">模型名称<input name="model" spellcheck="false"></label>'+
        '<label class="tx-field">API 密钥<input name="api_key" type="password" autocomplete="new-password"></label>'+
        '<label class="tx-check"><input name="clear_key" type="checkbox">删除已保存的密钥</label></div>'+
        '<p class="tx-msg" data-fields="mymemory">启用后，选文会发送到 MyMemory。每次最多 1,500 字符，请手动选择原文语言。</p>'+
        '<div class="tx-actions"><button class="button primary" type="submit">保存设置</button><span class="tx-msg" role="status"></span></div></form>';
      const form=section.querySelector('form'), fields=form.elements, status=form.querySelector('[role=status]');
      let storedPath=value.local_model_path || '';
      const modelText = data => {
        form.querySelector('[data-model]').textContent = data.local_model || '尚未配置';
        form.querySelector('[data-status]').textContent = data.local_available
          ? (data.local_status || '已就绪，可离线使用。') : '缺少模型文件或本机运行程序，请检查模型路径和安装目录。';
      };
      fields.provider.value=value.provider || 'local'; modelText(value);
      fields.local_model_path.value=storedPath; fields.api_base.value=value.api_base || ''; fields.model.value=value.model || '';
      fields.api_key.placeholder=value.key_configured ? '已配置，留空沿用' : '如接口需要，请填写';
      const toggle = () => {
        for (const group of form.querySelectorAll('[data-fields]')) {
          group.hidden=group.dataset.fields!==fields.provider.value;
          group.querySelectorAll('input').forEach(input=>input.disabled=group.hidden);
        }
      };
      fields.provider.onchange=toggle; toggle();
      form.querySelector('.tx-reset').onclick=()=>{fields.local_model_path.value='';status.textContent='点击保存后切换为内置模型。';};
      form.onsubmit=async event=>{
        event.preventDefault();
        const button=form.querySelector('[type=submit]'); if(button.disabled)return;
        const provider=fields.provider.value, payload={provider};
        if(provider==='local' && fields.local_model_path.value.trim()!==storedPath) payload.local_model_path=fields.local_model_path.value.trim();
        if(provider==='custom') Object.assign(payload,{api_base:fields.api_base.value.trim(),model:fields.model.value.trim(),api_key:fields.api_key.value,clear_key:fields.clear_key.checked});
        button.disabled=true;status.textContent='正在保存…';
        try {
          const result=await api(endpoint,{method:'PUT',body:JSON.stringify(payload)});
          if (!section.isConnected) return;
          storedPath=result.local_model_path || ''; fields.local_model_path.value=storedPath; modelText(result);
          fields.api_key.value='';fields.clear_key.checked=false;
          fields.api_key.placeholder=result.key_configured?'已配置，留空沿用':'如接口需要，请填写';
          status.textContent='设置已保存。';
        } catch(error){status.textContent=error.message;} finally{button.disabled=false;}
      };
    } catch(error) { if(section.isConnected)section.textContent=error.message; }
  }
  async function terms(section) {
    section.textContent='正在读取术语表…';
    try {
      const config=await api(endpoint);if(!section.isConnected)return;
      const doc=currentDoc(), entries=(config.glossary || []).map(row=>({...row}));
      const docId=doc?String(doc.id):'';
      section.innerHTML='<div class="tx-jobs-heading"><h3>翻译术语</h3><button class="button small" data-add>添加术语</button></div>'+
        '<label class="tx-field">适用范围<select name="scope"><option value="">全部文献</option>'+
        (doc?'<option value="'+esc(docId)+'">本文献 · '+esc(doc.title)+'</option>':'')+'</select></label>'+
        '<p class="tx-msg">为原词指定首选译法，可限定原文语言和译文语言。保存后用于后续本地翻译。</p>'+
        '<div class="tx-terms-list"></div><div class="tx-actions"><button class="button primary" data-save>保存术语表</button>'+
        '<span class="tx-msg" role="status"></span></div>';
      const scope=section.querySelector('[name=scope]'), list=section.querySelector('.tx-terms-list'), result=section.querySelector('[role=status]');
      if (doc) scope.value=docId;
      function render() {
        const rows=entries.map((entry,index)=>({entry,index})).filter(x=>String(x.entry.doc_id || '')===scope.value);
        list.innerHTML=rows.map(({entry,index})=>'<div class="tx-term" data-entry="'+index+'"><div><label class="tx-field">原词<input name="source" value="'+esc(entry.source)+'"></label>'+
          '<label class="tx-field">首选译法<input name="target" value="'+esc(entry.target)+'"></label></div>'+
          '<div><label class="tx-field">原文语言<select name="from_lang">'+languageOptions(entry.from_lang || '',{any:true})+'</select></label>'+
          '<label class="tx-field">译文语言<select name="to_lang">'+languageOptions(entry.to_lang || '',{any:true})+'</select></label>'+
          '<button class="button small" data-remove>移除</button></div></div>').join('') || '<p class="tx-empty">此范围内尚无术语。</p>';
      }
      scope.onchange=render;
      list.oninput=event=>{
        const field=event.target, row=field.closest('[data-entry]');
        if(row && field.name){entries[Number(row.dataset.entry)][field.name]=field.value;result.textContent='有待保存的修改。';}
      };
      list.onclick=event=>{
        const button=event.target.closest('[data-remove]'); if(!button)return;
        entries.splice(Number(button.closest('[data-entry]').dataset.entry),1);render();result.textContent='保存后移除该术语。';
      };
      section.querySelector('[data-add]').onclick=()=>{
        const entry={source:'',target:'',from_lang:'',to_lang:''};
        if(scope.value)entry.doc_id=doc.id;
        entries.push(entry);render();list.lastElementChild.querySelector('input').focus();result.textContent='';
      };
      const save=section.querySelector('[data-save]');
      save.onclick=async()=>{
        if(save.disabled)return;
        const invalid=entries.find(row=>!String(row.source || '').trim() || !String(row.target || '').trim());
        if(invalid){scope.value=String(invalid.doc_id || '');render();result.textContent='请填写每项术语的原词和译法，或移除空项。';return;}
        save.disabled=true;result.textContent='正在保存…';
        try {
          // Merge only this editor's visible scopes; other books may have been edited meanwhile.
          const fresh=await api(endpoint), scopes=new Set(['',...(doc?[docId]:[])]);
          const original=(config.glossary || []).filter(row=>scopes.has(String(row.doc_id || '')));
          const current=(fresh.glossary || []).filter(row=>scopes.has(String(row.doc_id || '')));
          if(JSON.stringify(original)!==JSON.stringify(current))throw Error('术语表已在另一个窗口更改。请重新打开术语表后合并修改。');
          const merged=[...(fresh.glossary || []).filter(row=>!scopes.has(String(row.doc_id || ''))),...entries.filter(row=>scopes.has(String(row.doc_id || '')))];
          const update=await api(endpoint,{method:'PUT',body:JSON.stringify({glossary:merged})});
          config.glossary=update.glossary || merged;result.textContent='术语表已保存。';
        } catch(error){result.textContent=error.message;} finally{save.disabled=false;}
      };
      render();
    } catch(error){if(section.isConnected)section.textContent=error.message;}
  }
  return {settings,terms};
}
