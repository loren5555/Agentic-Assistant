import {callStatus, draftDecision, showCall} from './agents.js';
import {lines} from './records.js';
import {
  $,
  state,
  labels,
  terminal,
  el,
  button,
  externalLink,
  notice,
  date,
  duration,
  badge,
  api,
  confirmDialog,
  requestRefresh
} from './ui.js';

function selection() {
  $('selected-count').textContent = state.selected.size ? `已选 ${state.selected.size} 条` : '';
  $('archive-selected').disabled = !state.selected.size;
  $('archive-selected').textContent = $('archive-view').value === 'archived' ? '移回当前记录' : '归档所选';
  $('delete-selected').disabled = !state.selected.size;
  $('select-page').checked = state.items.length > 0 && state.items.every(item => state.selected.has(item.id));
  $('select-page').indeterminate = state.items.some(item => state.selected.has(item.id)) && !$('select-page').checked;
}

function renderRuns(data) {
  const counts = data.counts;
  $('execution-mix').textContent = `完成 ${counts.SUCCESS || 0} · 运行中 ${counts.PENDING || 0} · 失败 ${(counts.ERROR || 0)+(counts.MAX_RECOVERY_ATTEMPTS_EXCEEDED || 0)}`;
  state.page = data.page;
  state.items = data.items;
  const rows = document.createDocumentFragment();
  for (const run of data.items) {
    const row = el('tr');
    const check = el('td', undefined, 'check');
    const input = el('input');
    input.type = 'checkbox';
    input.checked = state.selected.has(run.id);
    input.setAttribute('aria-label', `选择 ${run.title}`);
    input.onchange = () => {
      if (input.checked && state.selected.size >= 50) {
        input.checked = false;
        notice('每次最多选择 50 条记录。请先处理当前选择。', true);
      } else {
        input.checked ? state.selected.add(run.id) : state.selected.delete(run.id);
      }
      selection();
    };
    check.append(input);
    row.append(check);
    const title = el('td');
    title.append(button(run.title, () => openDetail(run.id), 'run-title'));
    row.append(title);
    const trigger = el('td');
    if (run.trigger) trigger.append(el('span', run.trigger, 'trigger-tag'));
    else trigger.textContent = '—';
    row.append(trigger);
    const status = el('td');
    status.append(badge(run.status));
    row.append(status);
    row.append(el('td', date(run.created_at)), el('td', duration(run.duration_ms)));
    const action = el('td');
    action.append(button('查看 →', () => openDetail(run.id), 'row-open'));
    row.append(action);
    rows.append(row);
  }
  $('runs').replaceChildren(rows);
  $('empty').hidden = !!data.items.length;
  $('page-info').textContent = `共 ${data.total} 条 · 第 ${data.page} / ${Math.max(1,Math.ceil(data.total/data.page_size))} 页`;
  $('previous').disabled = data.page <= 1;
  $('next').disabled = data.page * data.page_size >= data.total;
  selection();
}

function links(title, items) {
  const group = el('div');
  group.append(el('h3', title));
  if (!items.length) group.append(el('p', '无', 'hint'));
  for (const item of items) group.append(button(`${item.title} · ${labels[item.status]||item.status}`, () => openDetail(item.id), 'link-button'));
  return group;
}
async function openDetail(id, number, subject) {
  state.detail = id;
  state.detailSubject = subject;
  state.detailSignature = null;
  const drawer = $('drawer');
  $('detail-title').textContent = '读取执行详情…';
  $('detail-content').replaceChildren();
  $('detail-actions').replaceChildren();
  $('detail-meta').replaceChildren();
  if (!drawer.open) drawer.showModal();
  else $('close-detail').focus();
  drawer.scrollTop = 0;
  await refreshDetail();
  if (number != null && state.detail === id) revealStep(id, number);
}

function stepId(workflow, number) {
  return `activity-step-${workflow}-${number}`;
}

function revealStep(workflow, number) {
  const node = $(stepId(workflow, number));
  if (!node || !$('drawer').open) return false;
  for (let branch = node; branch; branch = branch.parentElement.closest('.activity-step, .activity-workflow')) {
    branch.open = true;
  }
  const summary = node.firstElementChild;
  summary.focus({preventScroll: true});
  summary.scrollIntoView({block: 'nearest'});
  return true;
}

export async function openStep(workflow, number, subject) {
  if (!revealStep(workflow, number)) await openDetail(workflow, number, subject);
}

const eventLabels = {
  input: '输入',
  evidence: '材料与证据',
  decision: '助手决定',
  feedback: '人工反馈与审批',
  result: '成果',
  result_link: '成果链接',
  error: '错误',
  disposition: '处理状态',
  reuse: '复用检查点'
};

function timeline(events, stepIds) {
  const section = el('section', undefined, 'execution-timeline');
  section.append(el('h3', '执行经过'));
  const items = el('ol');
  for (const event of events) {
    const row = el('li');
    const meta = el('div', undefined, 'execution-event-meta');
    const label = eventLabels[event.kind];
    if (label) meta.append(el('span', label, 'quiet-tag'));
    meta.append(el('span', event.time ? date(event.time) : '时间未记录'));
    row.append(meta, el('h4', event.title || label || '已保存记录'));
    const link = externalLink('打开相关页面 ↗', event.url);
    if (link) row.append(link);
    if (stepIds.has(stepId(event.workflow, event.number))) {
      row.append(button('查看这一步', () => revealStep(event.workflow, event.number), 'link-button'));
    }
    const details = event.details || [];
    let target = row;
    if (!['feedback', 'error'].includes(event.kind) && details.join('').length > 800) {
      target = el('details', undefined, 'execution-event-content');
      target.append(el('summary', '展开记录内容'));
      row.append(target);
    }
    for (const detail of details) target.append(el('p', detail, 'trace-text'));
    items.append(row);
  }
  section.append(items);
  return section;
}

function workReport(report) {
  const section = el('section', undefined, 'step-report');
  section.append(el('h3', '工作报告'));
  if (report.summary) section.append(el('p', report.summary, 'step-report-summary'));
  for (const group of report.sections) {
    const list = el('ul');
    for (const entry of group.items) {
      const row = el('li');
      row.append(externalLink(entry.text, entry.url) || el('span', entry.text));
      if (entry.detail) row.append(el('p', entry.detail, 'step-report-detail'));
      list.append(row);
    }
    section.append(el('h4', group.title), list);
  }
  return section;
}

function renderStep(step, subject) {
  const node = el('details', undefined, 'activity-step');
  node.id = stepId(step.workflow, step.number);
  const heading = el('summary', step.subject ? `${step.action} · ${step.subject}` : step.action);
  if (step.module) heading.append(el('span', step.module, 'quiet-tag'));
  if (step.report?.preview) heading.append(el('span', step.report.preview, 'step-preview'));
  node.append(heading);
  node.append(step.report ? workReport(step.report) : lines('工作报告', step.error?.length ? step.error : step.result));
  const checkpoint = {saved: '已保存检查点', error: '检查点记录了错误', reused: '已复用检查点'}[step.checkpoint];
  const calls = step.calls?.length ? step.calls : (step.call ? [step.call] : []);
  const technical = el('details', undefined, 'step-technical');
  technical.id = `${node.id}-technical`;
  technical.append(el('summary', calls.length ? `技术记录 · ${calls.length} 次 Agent 调用` : '技术记录'));
  if (step.time || checkpoint) {
    technical.append(el('p', [step.time && date(step.time), checkpoint].filter(Boolean).join(' · '), 'hint'));
  }
  if (calls.length) {
    const list = el('ul', undefined, 'step-call-list');
    for (const call of calls) {
      const status = callStatus(call.status);
      const invocation = status && call.module === 'Writer' ? `调用${status}` : status;
      const name = [call.module || step.module, draftDecision(call), invocation, call.model, call.time && date(call.time)]
        .filter(Boolean).join(' · ');
      const item = el('li');
      const open = button(name ? `查看调用 · ${name}` : '查看 Agent 调用',
        () => showCall({...step, call}, step.workflow, step.subject || subject), 'link-button');
      open.setAttribute('aria-haspopup', 'dialog');
      item.append(open);
      list.append(item);
    }
    technical.append(el('h3', 'Agent 调用'), list);
  }
  if (step.input?.length) technical.append(lines('保存的步骤输入', step.input));
  if (step.error?.length) technical.append(lines('保存的步骤错误', step.error));
  if (step.result?.length) technical.append(lines('保存的步骤输出', step.result));
  if (technical.children.length > 1) node.append(technical);
  return node;
}

function renderStepTree(branch, steps) {
  const tree = el('ul', undefined, 'activity-tree');
  for (const entry of branch) {
    let node;
    if (entry.number != null) {
      node = steps.get(stepId(entry.workflow, entry.number));
    } else {
      node = el('details', undefined, 'activity-workflow');
      node.id = `activity-workflow-${entry.workflow}`;
      node.append(el('summary', entry.title));
    }
    if (entry.children?.length) node.append(renderStepTree(entry.children, steps));
    const row = el('li');
    row.append(node);
    tree.append(row);
  }
  return tree;
}

async function refreshDetail() {
  const id = state.detail;
  if (!id) return;
  try {
    const data = await api(`/panel/runs/${encodeURIComponent(id)}/activity`);
    if (state.detail !== id || !$('drawer').open) return;
    if (!data.run) throw new Error('服务版本需要更新');
    const signature = JSON.stringify({
      ...data,
      run: {
        ...data.run,
        duration_ms: null
      }
    });
    if (state.detailSignature === signature) {
      const elapsed = $('detail-duration');
      if (elapsed) elapsed.textContent = duration(data.run.duration_ms);
      return;
    }
    state.detailSignature = signature;
    const run = data.run;
    const subject = data.subject || state.detailSubject || run.title;
    $('detail-title').textContent = subject;
    const meta = el('div');
    meta.append(badge(run.status));
    if (run.trigger) meta.append(el('span', run.trigger, 'trigger-tag'));
    const fields = el('div', undefined, 'detail-kv');
    for (const [key, value] of [
        ['工作流', run.title],
        ['创建时间', date(run.created_at)],
        ['结束时间', date(run.completed_at)],
        ['耗时', duration(run.duration_ms)]
      ]) {
      const entry = el('span', value);
      if (key === '耗时') entry.id = 'detail-duration';
      fields.append(el('div', key), entry);
    }
    meta.append(fields);
    $('detail-meta').replaceChildren(meta);
    const actions = [];
    if (!terminal.has(run.status)) actions.push(button('取消任务', () => confirmCancel(run)));
    if (['ERROR', 'CANCELLED', 'MAX_RECOVERY_ATTEMPTS_EXCEEDED'].includes(run.status)) actions.push(button('恢复执行', () => resume(run)));
    if (terminal.has(run.status)) actions.push(button('删除记录', () => deletePreview([id]), 'danger subtle'));
    $('detail-actions').replaceChildren(...actions);
    const content = document.createDocumentFragment();
    const events = data.events || [];
    const rootKinds = new Set(events.filter(event => event.workflow === id && event.number == null).map(event => event.kind));
    if (!rootKinds.has('input')) content.append(lines('任务输入', data.input));
    if (data.error?.length && !rootKinds.has('error')) content.append(lines('错误信息', data.error));
    if (!rootKinds.has('result')) content.append(lines('执行结果', data.result));
    const steps = new Map((data.steps || []).map(step => {
      const node = renderStep(step, subject);
      return [node.id, node];
    }));
    const stepsTitle = el('h3', '业务步骤');
    stepsTitle.tabIndex = -1;
    if (events.length && steps.size) {
      content.append(button('跳转到业务步骤 ↓', () => {
        stepsTitle.focus({preventScroll: true});
        stepsTitle.scrollIntoView({block: 'start'});
      }, 'link-button'));
    }
    if (events.length) content.append(timeline(events, steps));
    if (steps.size) content.append(stepsTitle, renderStepTree(data.step_tree || data.steps, steps));
    else content.append(el('p', '业务步骤未记录。', 'hint'));
    if (data.more_steps) content.append(el('p', '此处显示部分记录。打开下级任务可查看其保存的步骤。', 'hint'));
    if (data.children.length) content.append(links('下级任务', data.children));
    if (data.parents.length) content.append(links('所属任务', data.parents));
    const disclosures = '.activity-step, .activity-workflow, .step-technical';
    const active = document.activeElement?.closest(disclosures);
    const previous = new Map([...$('detail-content').querySelectorAll(disclosures)]
      .map(node => [node.id, node.open]));
    for (const node of content.querySelectorAll(disclosures)) {
      node.open = previous.get(node.id) ?? node.classList.contains('activity-workflow');
    }
    $('detail-content').replaceChildren(content);
    if (active && !$('record-dialog').open) $(active.id)?.firstElementChild.focus({preventScroll: true});
  } catch (error) {
    if (state.detail === id) $('detail-content').replaceChildren(el('p', '无法加载业务记录。请确认服务已运行新版后端。', 'hint'));
  }
}

function closeDetail() {
  state.detail = null;
  $('drawer').close();
}

function confirmCancel(run) {
  confirmDialog('取消当前任务？', '取消只针对本条执行。正在进行的模型、网络或脚本调用可能继续到返回；子任务不会自动取消。', el('strong', run.title), async () => {
    const result = await api(`/panel/runs/${encodeURIComponent(run.id)}/cancel`, {
      method: 'POST'
    });
    notice(`取消已记录：${run.title}。${result.note}`);
  }, '确认取消');
}
async function resume(run) {
  try {
    const result = await api(`/workflows/${encodeURIComponent(run.id)}/resume`, {
      method: 'POST',
      body: JSON.stringify({
        request_id: crypto.randomUUID()
      })
    });
    notice(`恢复请求已提交：${run.title}。恢复任务 ID：${result.id}`);
    await requestRefresh();
  } catch (error) {
    notice(error.message, true);
  }
}
async function deletePreview(ids) {
  try {
    const data = await api('/panel/delete-preview', {
      method: 'POST',
      body: JSON.stringify({
        ids
      })
    });
    const content = el('div');
    for (const item of data.items) {
      const node = el('div', undefined, 'preview-item');
      node.append(el('strong', item.title), el('span', item.allowed ? `可删除 · ${item.references.step_count} 个检查点` : `保留 · ${item.reasons.join('；')}`));
      if (item.allowed) node.append(el('small', ` · 保留 ${item.references.children.length} 个子任务`));
      content.append(node);
    }
    confirmDialog('删除执行记录', '仅删除所选 DBOS 记录及其检查点。Notion 内容和业务索引保留；子任务不会被递归删除。删除后将无法从这些检查点恢复。', content, async () => {
      const result = await api('/panel/delete', {
        method: 'POST',
        body: JSON.stringify({
          ids,
          token: data.token
        })
      });
      const removed = result.items.filter(item => item.status === 'deleted');
      for (const item of removed) {
        state.selected.delete(item.id);
        if (state.detail === item.id) closeDetail();
      }
      notice(`已删除 ${removed.length} 条记录。` + result.items.filter(item => item.status !== 'deleted').map(item => `\n保留 ${data.items.find(row=>row.id===item.id)?.title||item.id}：${item.error||item.reasons.join('；')}`).join(''));
    }, `删除 ${data.allowed_count} 条记录`);
    $('confirm-action').disabled = !data.allowed_count;
  } catch (error) {
    notice(error.message, true);
  }
}

async function refreshExecutions() {
  const params = new URLSearchParams({
    page: state.page,
    page_size: 25,
    scope: $('all-levels').checked ? 'all' : 'roots',
    status: $('status').value,
    job: $('job').value,
    search: $('search').value.trim(),
    archive: $('archive-view').value,
    since: $('since').value
  });
  const data = await api(`/panel/runs?${params}`);
  renderRuns(data);

}

function bindExecutions() {
  $('filters').onsubmit = event => {
    event.preventDefault();
    state.page = 1;
    state.selected.clear();
    requestRefresh();
  };
  for (const id of ['job', 'status', 'since', 'all-levels', 'archive-view']) $(id).onchange = () => {
    if (id === 'archive-view' && $('archive-view').value === 'archived') {
      $('since').value = 'all';
      $('all-levels').checked = true;
    }
    state.page = 1;
    state.selected.clear();
    requestRefresh();
  };
  $('previous').onclick = () => {
    state.page--;
    requestRefresh();
  };
  $('next').onclick = () => {
    state.page++;
    requestRefresh();
  };

  $('select-page').onchange = event => {
    for (const item of state.items) {
      if (!event.target.checked) state.selected.delete(item.id);
      else if (state.selected.size < 50) state.selected.add(item.id);
      else notice('每次最多选择 50 条记录。', true);
    }
    [...$('runs').querySelectorAll('input[type=checkbox]')].forEach((input, index) => {
      input.checked = state.selected.has(state.items[index].id);
    });
    selection();
  };
  $('archive-selected').onclick = async () => {
    const ids = [...state.selected];
    const archived = $('archive-view').value === 'current';
    try {
      const {handled} = await api('/panel/archive', {
        method: 'POST', body: JSON.stringify({ids, archived})
      });
      state.selected.clear();
      const skipped = ids.length - handled.length;
      notice(`${archived ? '已归档' : '已移回当前记录'} ${handled.length} 条。` +
        (skipped ? `跳过 ${skipped} 条未结束或已不存在的记录。` : ''));
      await requestRefresh();
    } catch (error) {
      notice(error.message, true);
    }
  };
  $('delete-selected').onclick = () => deletePreview([...state.selected]);
  $('close-detail').onclick = closeDetail;
  $('drawer').addEventListener('close', () => {
    if (!$('drawer').open) state.detail = null;
  });
  $('drawer').addEventListener('click', event => {
    if (event.target !== $('drawer')) return;
    const {left, right, top, bottom} = $('drawer').getBoundingClientRect();
    if (event.clientX < left || event.clientX > right || event.clientY < top || event.clientY > bottom) closeDetail();
  });

  $('show-errors').onclick = () => {
    $('archive-view').value = 'current';
    $('status').value = 'FAILED';
    $('search').value = '';
    $('job').value = '';
    $('since').value = 'all';
    $('all-levels').checked = true;
    state.page = 1;
    state.selected.clear();
    requestRefresh();
  };
}
export {
  openDetail,
  closeDetail,
  refreshDetail,
  refreshExecutions,
  bindExecutions
};
