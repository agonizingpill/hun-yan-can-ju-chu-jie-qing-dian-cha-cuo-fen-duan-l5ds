import {el} from '../dom.js';
import {room} from '../banquet-api.js';
import {caseState,lineSource,segments,tableState} from '../custody-state.js';
import {action} from '../forms.js';
import {status,titleBlock} from '../widgets.js';
import {pill} from '../components/pill.js';

export async function close(root,role) {
  const sections=el('div',{class:'floor'});
  async function load(message) {
    const data=await room.layout();
    const cards=await Promise.all(data.tables.map(async table=>{
      const assigned=data.placements.filter(line=>line.table_code===table.code)
        .map(line=>data.cases.find(item=>item.code===line.case_code));
      const waiting=assigned.filter(item=>item.state!=='closed').length;
      const card=el('section',{class:'action'},el('h2',{},table.code+' · '+table.hall),pill(tableState,table.state),
        el('p',{},table.party+' · '+table.runner),el('p',{},assigned.length+' 箱交接 · '+waiting+' 箱仍待处理'),
        ...assigned.map(item=>el('p',{class:'tray'},item.code+' ',pill(caseState,item.state))));

      // 撤席页给复核员看各箱对账建议（只读摘要，操作在“撤席对账”页）。
      const view=await room.reconcile(table.code);
      if(view.missing_cases.length) {
        if(view.suggestion) {
          card.append(el('h3',{},'各箱建议 · 账版本 v'+view.suggestion.ledger_version));
          card.append(el('div',{class:'records'},view.suggestion.lines.map(line=>
            el('article',{class:'record'},el('h3',{},line.case_code+' · 缺 '+line.missing),
              el('dl',{},el('dt',{},'建议段'),el('dd',{},segments[line.segment]),
                el('dt',{},'依据'),el('dd',{},lineSource[line.source]))))));
        } else {
          card.append(status(view.latest_status==='withdrawn'
            ?'对账建议已按新账撤下，需重算。':'缺件箱尚未形成对账建议（回单未齐或凑不平）。','error'));
        }
      }

      if(role==='reviewer'&&table.state==='arranged'&&assigned.length) {
        card.append(action('clear-'+table.code,[],'签撤席',async ()=>{
          await room.clear(table.code);
          await load(table.code+' 已签撤席。');
        }));
      }
      return card;
    }));
    sections.replaceChildren(message?status(message,'ok'):null,...cards);
  }
  root.replaceChildren(titleBlock('曼禾 · 撤席签收','宴台收场单','清点和差错交接完成后，复核员确认撤席；各箱对账建议一并过目。'),
    sections);
  await load();
}
