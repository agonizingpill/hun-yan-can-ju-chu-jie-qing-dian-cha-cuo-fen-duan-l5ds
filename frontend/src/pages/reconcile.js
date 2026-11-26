import {el} from '../dom.js';
import {room} from '../banquet-api.js';
import {desk,lineSource,reconcileStatus,segments,tableState} from '../custody-state.js';
import {action,input,mayWrite,picker,ratio} from '../forms.js';
import {status,titleBlock} from '../widgets.js';
import {pill} from '../components/pill.js';

const THREE_SEGMENTS=['outbound','table','collection'];

export async function reconcile(root,role) {
  const ledger=el('section',{class:'action'});
  const board=el('section',{class:'ledger'});

  async function load(message) {
    const data=await room.layout();
    const tables=data.tables;
    const activeCode=desk.table && tables.some(t=>t.code===desk.table) ? desk.table
      : (tables[0]?.code || null);
    desk.table=activeCode;

    ledger.replaceChildren(el('h2',{},'三段回单与对账'),message?status(message,'ok'):null);
    if(!activeCode){ledger.append(status('暂无宴台。'));board.replaceChildren();return;}

    const view=await room.reconcile(activeCode);
    const receiptMap=Object.fromEntries(view.receipts.map(r=>[r.segment,r.missing_total]));
    const canWrite=mayWrite(role);

    // 左栏：宴台选择 + 三段回单（来晚或改数照收，同段覆盖）。
    const switcher=el('label',{},el('span',{},'撤席宴台'),
      el('select',{name:'table_code',onchange:event=>{desk.table=event.target.value;load();}},
        tables.map(t=>el('option',{value:t.code,selected:t.code===activeCode?'':undefined},
          t.code+' · '+t.hall))));
    ledger.append(switcher);
    const tableRow=tables.find(t=>t.code===activeCode);
    ledger.append(el('p',{},'账版本 v'+tableRow.ledger_version+' · ',pill(tableState,tableRow.state)));
    if(canWrite) {
      ledger.append(action('receipt',[
        picker('segment','交接段',THREE_SEGMENTS.map(s=>[s,segments[s]])),
        input('missing_total','该段回单缺件总数',{type:'number',min:'0',max:'999',value:'0'}),
      ],'签入/改回单',async form=>{
        await room.receipt({table_code:activeCode,segment:form.get('segment'),
          missing_total:Number(form.get('missing_total'))});
        await load('回单已照收，旧建议按新账撤下。');
      }));
    } else {
      ledger.append(status('只读角色不能签回单或出建议。'));
    }

    drawBoard(view,role);

    function drawBoard(view,role) {
      board.replaceChildren(el('h2',{},activeCode+' · 各箱建议'));
      // 三段回单现状。
      board.append(el('div',{class:'records grid'},view.receipts.map(r=>el('article',{class:'record'},
        el('h3',{},segments[r.segment]),
        el('dl',{},el('dt',{},'回单缺件'),el('dd',{},r.missing_total==null?'未到':String(r.missing_total)))))));

      // 缺件箱清单。
      if(!view.missing_cases.length) {
        board.append(status('该宴台暂无清点缺件箱。'));
      } else {
        board.append(el('h3',{},'缺件箱（整箱归一段）'));
        board.append(el('div',{class:'scroll'},el('table',{},
          el('thead',{},el('tr',{},...['箱码','缺件','已归责段','差错状态'].map(h=>el('th',{scope:'col'},h)))),
          el('tbody',{},view.missing_cases.map(c=>el('tr',{},
            el('td',{},c.case_code),el('td',{},String(c.missing)),
            el('td',{},c.fixed?segments[c.fixed]:'—'),
            el('td',{},c.state)))))));
      }

      // 现行建议或不出建议原因。
      const sug=view.suggestion;
      if(sug) {
        board.append(el('p',{class:'callout'},pill(reconcileStatus,sug.status),
          ' 账版本 v'+sug.ledger_version+' · 票比之和 '+sug.total_score));
        board.append(el('div',{class:'scroll'},el('table',{},
          el('thead',{},el('tr',{},...['箱码','建议交接段','缺件','依据','票比分'].map(h=>el('th',{scope:'col'},h)))),
          el('tbody',{},sug.lines.map(line=>el('tr',{},
            el('td',{},line.case_code),
            el('td',{},segments[line.segment]),
            el('td',{},String(line.missing)),
            el('td',{},lineSource[line.source]),
            el('td',{},line.source==='model'?ratio(line.score/10000):'—')))))));
        // 三段合计核对回单。
        const totals=Object.fromEntries(THREE_SEGMENTS.map(s=>[s,0]));
        sug.lines.forEach(l=>{totals[l.segment]+=l.missing;});
        board.append(el('p',{class:'mono'},'三段合计：'+THREE_SEGMENTS
          .map(s=>segments[s]+' '+totals[s]+' / 回单 '+(receiptMap[s]??'未到')).join(' · ')));
      } else if(view.latest_status==='withdrawn') {
        board.append(status('旧建议已按新账撤下，请重新生成。','error'));
      } else {
        board.append(status('当前没有现行建议。'));
      }

      // 复核员出建议；凑不平或回单未齐时后端整台不出建议。
      if(role==='reviewer') {
        board.append(action('suggest',[],'按当前账生成建议',async ()=>{
          const result=await room.suggest(activeCode);
          if(result.status==='unavailable') {
            await load(result.reason||'整台不出建议');
            return;
          }
          await load(activeCode+' 建议已生成，三段均对上回单。');
        }));
      }
    }
  }

  root.replaceChildren(titleBlock('曼禾 · 撤席对账','三段回单与各箱建议',
      '每箱缺件整算一段：先扣已归责件数，其余箱取模型票比之和最高且三段对上回单的分法；回单来晚或改数照收，凑不平整台不出建议。'),
    el('div',{class:'split'},ledger,board));
  await load();
}
