// Read individual provider invocations only when their detail sheet is opened.
import {$, api, el, button, date, duration, notice} from './ui.js';
import {recordList, showRecord, fields, lines} from './records.js';
import {openDetail} from './executions.js';

const statuses = {
  running: '最后记录为运行中',
  success: '成功',
  error: '失败',
  timeout: '超时',
  cancelled: '已取消'
};
export const callStatus = status => Object.hasOwn(statuses, status) ? statuses[status] : null;

const missing = '未记录';
const count = value => Number.isFinite(value) ? value.toLocaleString('zh-CN') : missing;
const elapsed = value => value == null ? missing : value < 1000 ? `${value} 毫秒` : duration(value);
const totalTokens = call => Number.isFinite(call.tokens_in) && Number.isFinite(call.tokens_out)
  ? count(call.tokens_in + call.tokens_out)
  : missing;
const recorded = value => value == null || value === '' ? missing : value;

function payload(label, value, empty = '已记录为空') {
  const section = el('section', undefined, 'trace-payload');
  section.append(el('h4', label));
  if (value == null) section.append(el('p', missing, 'hint'));
  else if (value === '' || (typeof value === 'object' && !Object.keys(value).length)) {
    section.append(el('p', empty, 'hint'));
  } else {
    const text = typeof value === 'string' ? value : JSON.stringify(value, null, 2);
    section.append(el('pre', text));
  }
  return section;
}

function metadata(call, step, task) {
  const place = call.source === 'checkpoint' ? '已保存的工作流检查点'
    : call.harness === 'codex' ? 'Codex CLI 调用日志'
    : call.harness === 'pydantic-ai' ? 'PydanticAI 调用日志'
    : call.source === 'recorded' ? '调用日志' : missing;
  const body = el('div', undefined, 'invocation-meta');
  body.append(fields([
    ['所属任务', task], ['业务步骤', recorded(step.action)],
    ['模型', recorded(call.model)], ['状态', callStatus(call.status) || missing]
  ]));
  const details = el('details');
  details.append(el('summary', '调用时间、来源与用量'), fields([
    ['供应商', recorded(call.provider)], ['记录来源', place],
    ['开始时间', call.time ? date(call.time) : missing],
    ['耗时', elapsed(call.duration_ms)],
    ['DBOS 步骤重试序号', count(call.attempt)],
    ['输入 Token', count(call.tokens_in)], ['输出 Token', count(call.tokens_out)],
    ['缓存命中 Token', count(call.cached)]
  ]));
  body.append(details);
  return body;
}

function toolActions(actions, call, turn) {
  const section = el('section', undefined, 'trace-tool-actions');
  section.append(el('h4', '实际工具调用'));
  if (actions == null || !actions.length) {
    const recordedEmpty = actions != null && call.source !== 'checkpoint' && turn.output != null && !call.truncated;
    section.append(el('p', recordedEmpty ? '此轮记录没有工具调用' : missing, 'hint'));
    return section;
  }
  const requests = actions.filter(action => action && action.kind !== 'output');
  const confirmed = requests.filter(action => action.executed === true || call.harness === 'codex' ||
    (action.executed == null && action.result != null && !['retry-prompt', 'denied'].includes(action.status)));
  const unconfirmed = requests.filter(action => !confirmed.includes(action));
  if (confirmed.length) section.append(toolList(confirmed));
  else section.append(el('p', '未记录已执行的工具调用', 'hint'));
  if (unconfirmed.length) {
    section.append(el('h4', '模型请求的工具 · 执行未记录'), toolList(unconfirmed));
  }
  return section;
}

function toolList(actions) {
  const list = el('ol');
  for (const action of actions) {
    const row = el('li');
    const tool = el('details');
    const status = callStatus(action.status) || ({
      'tool-return': '已返回', 'retry-prompt': '返回重试提示', denied: '未获批准', completed: '已完成', failed: '失败'
    })[action.status];
    tool.append(el('summary', [action.name || '工具名未记录', status].filter(Boolean).join(' · ')));
    if (Number.isInteger(action.status)) tool.append(el('p', `退出码 ${action.status}`, 'hint'));
    tool.append(payload('参数', action.arguments), payload('工具结果', action.result));
    if (action.error != null) tool.append(payload('工具错误', action.error));
    row.append(tool);
    list.append(row);
  }
  return list;
}

function showTurn(turn, call) {
  const body = document.createDocumentFragment();
  const timing = [turn.time && date(turn.time), turn.duration_ms != null && elapsed(turn.duration_ms)].filter(Boolean);
  if (timing.length) body.append(el('p', timing.join(' · '), 'hint'));
  body.append(payload('此轮指令', turn.instructions),
    payload('此轮输入', turn.input),
    payload('此轮提供的工具定义', turn.tools_available, '此轮未提供工具'),
    toolActions(turn.tool_calls, call, turn),
    payload('此轮模型响应', turn.output));
  if (turn.usage != null) body.append(payload('此轮用量', turn.usage));
  if (turn.error != null) body.append(payload('此轮错误', turn.error));
  return body;
}

function showInput(call, fallback) {
  const body = document.createDocumentFragment();
  if (fallback) {
    body.append(lines('旧记录中的输入摘要', call.input));
    body.append(payload('旧记录中的工具名称', call.tools?.length ? call.tools : null));
  } else {
    const inputLabel = call.coverage?.input === 'cli_input' ? '提交给 Codex CLI 的输入' : '调用输入';
    body.append(payload('调用指令', call.instructions), payload(inputLabel, call.input),
      payload('提供给模型的工具定义', call.tools_available, '此次调用未提供工具'));
    if (call.source === 'checkpoint' && call.tools?.length) body.append(payload('旧记录中的工具名称', call.tools));
    if (call.tool_configuration != null) body.append(payload('CLI 工具配置', call.tool_configuration));
    if (call.output_schema != null) body.append(payload('响应格式要求', call.output_schema));
  }
  return body;
}

function showOutput(call, step, fallback) {
  const body = document.createDocumentFragment();
  const stepResult = step.result?.length ? step.result : null;
  const businessLabel = call.coverage?.result === 'cli_result_file' ? 'Codex 返回的业务结果' : 'Agent 业务输出';
  if (!fallback) {
    if (call.module === 'Writer' && typeof call.result?.content === 'string') {
      const {content, ...metadata} = call.result;
      body.append(payload('Writer 手稿', content), payload('手稿信息', metadata));
    } else {
      body.append(payload(businessLabel, call.result));
    }
  }
  if (call.checkpoint_result != null) {
    if (call.checkpoint_time) body.append(el('p', `检查点保存时间 · ${date(call.checkpoint_time)}`, 'hint'));
    body.append(payload('业务步骤的检查点结果', call.checkpoint_result));
  } else if (fallback && call.source !== 'recorded') {
    body.append(lines('业务步骤保存的结果', stepResult));
  }
  body.append(payload('模型响应', fallback ? null : call.model_output));
  if (call.error != null) body.append(payload('调用错误', call.error));
  else if (call.status === 'error' || call.status === 'timeout') body.append(payload('调用错误', null));
  if (call.checkpoint_error != null) body.append(payload('工作流检查点错误', call.checkpoint_error));
  else if (fallback && call.source !== 'recorded' && step.error?.length) {
    body.append(lines('工作流检查点错误', step.error));
  }
  return body;
}

function traceNavigator(call, step, fallback) {
  const layout = el('div', undefined, 'trace-layout');
  const nav = el('nav', undefined, 'trace-navigation');
  nav.setAttribute('aria-label', '调用记录顺序');
  const list = el('ol');
  const detail = el('section', undefined, 'trace-selection');
  const title = el('h3');
  title.setAttribute('aria-live', 'polite');
  const content = el('div');
  detail.append(title, content);
  const entries = [
    ['调用输入', () => showInput(call, fallback)],
    ...(call.turns || []).filter(Boolean).map((turn, index) => [`第 ${turn.number ?? index + 1} 轮`, () => showTurn(turn, call)]),
    ['调用结果', () => showOutput(call, step, fallback)]
  ];
  let selected = 0;
  const controls = entries.map(([label], index) => {
    const item = el('li');
    const control = button(label, () => select(index));
    control.setAttribute('aria-pressed', 'false');
    item.append(control);
    list.append(item);
    return control;
  });
  function select(index) {
    selected = index;
    const [label, render] = entries[index];
    title.textContent = label;
    content.replaceChildren(render());
    controls.forEach((control, i) => {
      control.setAttribute('aria-pressed', String(i === selected));
      control.tabIndex = i === selected ? 0 : -1;
    });
  }
  nav.addEventListener('keydown', event => {
    const controlsLast = controls.length - 1;
    const offsets = {ArrowLeft: -1, ArrowUp: -1, ArrowRight: 1, ArrowDown: 1};
    let target;
    if (event.key === 'Home') target = 0;
    else if (event.key === 'End') target = controlsLast;
    else if (Object.hasOwn(offsets, event.key)) target = Math.max(0, Math.min(controlsLast, selected + offsets[event.key]));
    else return;
    event.preventDefault();
    select(target);
    controls[target].focus();
  });
  nav.append(list);
  layout.append(nav, detail);
  select(0);
  return layout;
}

function renderInvocation(body, call, step, task, fallback, message) {
  const content = [metadata(call, step, task)];
  if (message) content.push(el('p', message, 'hint trace-note'));
  if (call.truncated) content.push(el('p', '部分字段超过记录上限，仅显示保留的内容。', 'hint trace-note'));
  if (!fallback && !call.turns?.length) content.push(el('p', '调用轮次未记录。', 'hint trace-note'));
  content.push(traceNavigator(call, step, fallback));
  body.replaceChildren(...content);
}

export async function showCall(step, workflow, task) {
  const call = step.call;
  const body = el('div', undefined, 'invocation-record');
  const actions = workflow ? [button('查看所属步骤', async () => {
    $('record-dialog').close();
    await openDetail(workflow, step.number ?? call.number, task);
  })] : [];
  showRecord(call.module || step.module || 'Agent', 'Agent 调用', body, actions);
  if (!call.id) {
    renderInvocation(body, call, step, task, true, '此调用包含旧版记录摘要。轮次明细未记录。');
    return;
  }
  const loading = el('p', '正在读取此次调用…', 'hint');
  loading.setAttribute('role', 'status');
  body.append(metadata(call, step, task), loading);
  const stillOpen = () => $('record-dialog').open && $('record-body').contains(body);
  try {
    const detail = await api(`/panel/calls/${encodeURIComponent(call.id)}`);
    if (stillOpen()) renderInvocation(body, {...call, ...detail}, step, task, false);
  } catch {
    if (stillOpen()) renderInvocation(body, call, step, task, true, '暂时无法读取调用明细，以下是已有摘要。');
  }
}

let next = null;
let calls = [];
let loading = false;
let browsingHistory = false;
let signature;

export async function loadCalls(more = false, background = false) {
  if (loading || (background && browsingHistory)) return;
  loading = true;
  try {
    const query = more && next != null ? '?' + new URLSearchParams({before: next}) : '';
    const data = await api('/panel/calls' + query);
    calls = more ? calls.concat(data.calls) : data.calls;
    next = data.next;
    browsingHistory = more;
    const version = JSON.stringify([calls, next]);
    if (version === signature) return;
    signature = version;
    renderCalls();
  } catch (error) {
    signature = undefined;
    $('agent-demo-list').replaceChildren(el('p', '暂时无法读取调用记录。', 'empty'));
    throw error;
  } finally {
    loading = false;
  }
}

function renderCalls() {
  const input = $('call-search');
  input.oninput = renderCalls;
  const term = input.value.trim().toLowerCase();
  const filtered = calls.filter(step => {
    const call = step.call || step;
    return [step.task, step.module, step.action, call.model, call.provider].join(' ').toLowerCase().includes(term);
  });
  $('call-count').textContent = `显示 ${filtered.length} / 已加载 ${calls.length}`;
  const container = $('agent-demo-list');
  container.replaceChildren(filtered.length
    ? recordList(['所属任务', '模块', '业务步骤', '供应商', '模型', '总 Token', '调用时间'], filtered.map(step => {
      const call = step.call
        ? {...step.call, id: step.id ?? step.call.id, time: step.call.time ?? step.time}
        : step;
      return {
        title: step.task,
        values: [call.module || missing, step.action || missing, call.provider || missing,
          call.model || missing, totalTokens(call), call.time ? date(call.time) : missing],
        open: () => showCall({...step, call}, step.workflow, step.task)
      };
    }))
    : el('p', '没有匹配的调用记录。', 'empty'));
  if (next != null) container.append(button('查看更早记录', () => loadCalls(true).catch(error => notice(error.message, true)), 'link-button'));
}
