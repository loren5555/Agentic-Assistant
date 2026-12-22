import {renderActivity} from './heatmaps.js';
import {renderUsage} from './usage.js';
// Real execution and scheduling summaries for the operations landing page.
import {
  $,
  el,
  button,
  externalLink,
  date,
  duration,
  badge,
  api,
  notice
} from './ui.js';
import {
  openDetail
} from './executions.js';

const focusedStates = {
  idle: '还没有生成推荐。可以在 Notion Ideas 为正在推进的 Idea 勾选 Daily Paper Watch。',
  no_topics: '本期没有符合条件的 Idea。可以在 Developing 或 Testing 等活跃状态的 Idea 勾选 Daily Paper Watch，并补充研究记录。',
  no_matches: '已完成本期检索，暂无符合推荐条件的新论文。',
  unavailable: '本期论文推荐未能完成。'
};

const focusedFailures = {
  collector: '采集主线候选', ranking: '排列主线候选', pool: '读取或更新发现池',
  ideas: '读取 Idea 研究记录', planning: '确定追踪范围', aminer: '检索 AMiner', arxiv: '检索 arXiv',
  evidence: '核实论文原文', assessment: '评估论文', writing: '撰写研究短文', storage: '读取已保存结果', workflow: '运行论文推荐'
};

function focusedLink(text, href, className) {
  return externalLink(text, href, className) || el('span', text, className);
}

const researchGroups = [
  ['action', '待我审阅', '暂无需要你处理的记录。'],
  ['result', '研究成果与覆盖范围', '暂无已保存的成果。'],
  ['issue', '近 7 天执行异常', '暂无已记录的执行异常。']
];

let researchSignature;
function renderResearch(research) {
  const signature = JSON.stringify(research ?? null);
  if (signature === researchSignature) return;
  researchSignature = signature;
  const container = $('research-items');
  if (!research) {
    $('research-snapshot').textContent = '此服务版本没有研究事项摘要。';
    container.replaceChildren();
    return;
  }
  $('research-snapshot').textContent = research.as_of
    ? `根据最近保存的研究记录 · 截至 ${date(research.as_of)} · 人工状态可能已更新`
    : '根据已保存的研究记录 · 人工状态可能已更新';
  const items = research.items || [];
  container.replaceChildren(...researchGroups.map(([kind, label, empty]) => {
    const group = el('section', undefined, 'research-group');
    const records = items.filter(item => item.kind === kind);
    group.append(el('h3', kind === 'action' ? label + ' · ' + records.length : label));
    if (kind === 'action' && records.length) {
      group.append(el('small', '先解除阻塞，再验收成果、审批任务、决定留存', 'hint'));
    }
    if (kind === 'issue' && records.length) {
      group.append(el('small', '近期失败记录，后续执行可能已恢复', 'hint'));
    }
    if (!records.length) group.append(el('p', empty, 'hint research-empty'));
    const more = el('details', undefined, 'research-more');
    more.append(el('summary', `另有 ${records.length - 3} 项`));
    records.forEach((item, index) => {
      const row = el('article', undefined, 'research-item');
      const title = el('h4', item.title || '未记录标题');
      if (item.priority) title.prepend(el('span', `优先级 ${item.priority}`, 'decision-priority'));
      if (item.count > 1) title.append(` · ${item.count} 次`);
      row.append(title);
      if (item.decision) row.append(el('p', item.decision, 'decision-question'));
      if (item.reason) row.append(el('p', item.reason));
      if (item.limitations) row.append(el('p', item.limitations, 'research-limits'));
      if (item.links?.length) {
        const links = el('details', undefined, 'research-links');
        links.append(el('summary', '查看本期文章'));
        for (const entry of item.links) {
          links.append(focusedLink(entry.title || '打开文章', entry.url, 'text-link'));
        }
        row.append(links);
      }
      const actions = el('div', undefined, 'research-item-actions');
      const notion = externalLink(item.link_label || (kind === 'result' ? '打开成果 ↗' : '打开 Notion ↗'), item.url);
      if (notion) actions.append(notion);
      if (item.workflow) actions.append(button('查看执行', () => openDetail(item.workflow, null, item.title), 'link-button'));
      if (item.time) {
        const time = new Date(item.time);
        if (Number.isFinite(time.valueOf())) {
          const stamp = el('time', date(item.time));
          stamp.dateTime = time.toISOString();
          actions.append(stamp);
        }
      }
      if (actions.childNodes.length) row.append(actions);
      (index < 3 ? group : more).append(row);
    });
    if (records.length > 3) group.append(more);
    return group;
  }));
}

function renderFocused(edition = {status: 'idle'}) {
  const mode = {light: '轻量追踪', deep: '深度追踪'}[edition.mode];
  $('focused-date').textContent = edition.day
    ? [edition.day, '上海日期', mode, edition.stale && '往期'].filter(Boolean).join(' · ') : '';
  const content = [];
  if (edition.papers?.some(paper => !paper.article_id)) {
    content.push(el('p', '历史简报仅记录论文线索，未生成研究短文。', 'hint'));
  }
  if (focusedStates[edition.status]) content.push(el('p', focusedStates[edition.status], 'hint'));
  if (edition.status === 'ready' && edition.failures?.length) {
    content.push(el('p', '本期有推荐，部分步骤未完成。', 'hint focused-failure'));
  }
  const failures = [...new Set((edition.failures || [])
    .filter(stage => Object.hasOwn(focusedFailures, stage))
    .map(stage => focusedFailures[stage]))];
  if (failures.length) content.push(el('p', `受影响的步骤 · ${failures.join('、')}`, 'hint focused-failure'));
  if (edition.failures?.includes('aminer') && edition.papers?.some(paper => paper.search_source === 'arxiv')) {
    content.push(el('p', '本期含 arXiv 补充结果。', 'hint'));
  }
  if (edition.ideas?.length) {
    const ideas = el('div', undefined, 'focused-paper-actions');
    ideas.append(el('span', '本期跟踪的 Idea ·', 'hint'),
      ...edition.ideas.map(idea => focusedLink(idea.title, idea.url, 'text-link')));
    content.push(ideas);
  } else if (edition.status === 'ready' || edition.status === 'no_matches') {
    content.push(el('p', '历史记录未保存本期跟踪的 Idea。', 'hint'));
  }
  for (const paper of edition.papers || []) {
    const row = el('article', undefined, 'focused-paper');
    const actions = el('div', undefined, 'focused-paper-actions');
    actions.append(focusedLink(`Idea · ${paper.idea.title}`, paper.idea.url, 'text-link'));
    actions.append(button('复制论文链接', async () => {
      try {
        await navigator.clipboard.writeText(paper.url);
        notice('已复制论文链接。');
      } catch {
        notice('浏览器无法访问剪贴板，可从论文标题复制链接。', true);
      }
    }, 'link-button'));
    row.append(focusedLink(paper.title, paper.url, 'record-link focused-paper-title'),
      el('p', paper.reason, 'focused-paper-reason'), actions);
    content.push(row);
  }
  $('focused-list').replaceChildren(...content);
}

async function refreshDashboard() {
  const data = await api('/panel/overview');
  $('chatgpt-status').hidden = !data.chatgpt;
  $('chatgpt-login').hidden = data.chatgpt !== 'login_required';
  $('chatgpt-connected').hidden = data.chatgpt !== 'connected';
  renderResearch(data.research);
  renderFocused(data.focused_papers);
  const covered = new Set((data.research?.items || [])
    .filter(item => item.kind === 'action' && item.page_id)
    .map(item => item.page_id.replaceAll('-', '')));
  const decisions = (data.resolutions || []).filter(item => !covered.has(item.page_id.replaceAll('-', '')));
  const resolutionList = $('resolution-list');
  $('resolution-panel').hidden = decisions.length === 0;
  $('resolution-count').textContent = `${decisions.length} 项待处理`;
  resolutionList.replaceChildren(...decisions.map(item => {
    const href = 'https://www.notion.so/' + encodeURIComponent(item.page_id.replaceAll('-', ''));
    const link = el('a', item.title, 'record-link resolution-title');
    link.href = href;
    const copy = el('div', undefined, 'activity-copy');
    copy.append(link);
    const open = el('a', '查看问题 ↗', 'text-link resolution-open');
    open.href = href;
    const row = el('div', undefined, 'activity-row resolution-row');
    row.append(el('span', '?', 'activity-symbol'), copy, open);
    return row;
  }));
  const counts = data.recent.counts;
  const states = data.states;
  $('count-all').textContent = Object.values(counts).reduce((a, b) => a + b, 0);
  $('count-running').textContent = states.PENDING || 0;
  $('home-completed').textContent = '流程成功 ' + (counts.SUCCESS || 0) + ' 次 · 查看记录 →';
  $('count-error').textContent = (states.ERROR || 0) + (states.MAX_RECOVERY_ATTEMPTS_EXCEEDED || 0);
  $('nav-error-count').textContent = $('count-error').textContent;
  $('nav-error-count').hidden = Number($('count-error').textContent) === 0;
  if (!$('view-statistics').hidden) renderActivity(data.activity);
  const usage = data.usage;
  $('review-count').textContent = usage.reviewed;
  $('artifact-count').textContent = usage.artifacts;
  $('home-calls').textContent = usage.calls.toLocaleString('zh-CN');
  const tokens = usage.input + usage.output;
  $('home-tokens').textContent = usage.measured ? new Intl.NumberFormat('en', {notation:'compact', maximumFractionDigits:2}).format(tokens) : '—';
  $('home-tokens').title = usage.measured ? tokens.toLocaleString('zh-CN') + ' Token' : '暂无完整用量记录';
  if (!$('view-statistics').hidden || !$('view-agents').hidden) renderUsage(usage.series);
  const rows = data.recent.items.slice(0, 4).map(run => {
    const row = el('div', undefined, 'activity-row');
    row.append(el('div', run.status === 'SUCCESS' ? '✓' : run.status === 'ERROR' ? '!' : '·', 'activity-symbol'));
    const copy = el('div', undefined, 'activity-copy');
    copy.append(button(run.title, () => openDetail(run.id), 'link-button'));
    if (run.trigger) copy.append(el('span', run.trigger + '触发', 'trigger-tag'));
    copy.append(el('small', `${date(run.created_at)} · ${duration(run.duration_ms)}`));
    row.append(copy, badge(run.status));
    return row;
  });
  $('recent-runs').replaceChildren(...(rows.length ? rows : [el('p', '过去 24 小时还没有执行记录。可提交一个任务，或安排定时计划。', 'empty')]));
  const queues = new Map();
  for (const item of data.queues) {
    if (!queues.has(item.queue_name)) queues.set(item.queue_name, []);
    queues.get(item.queue_name).push(`${item.status} ${item.count}`);
  }
  $('queues').replaceChildren(...([...queues].length ? [...queues].map(([name, counts]) => {
    const node = el('div', name, 'queue-chip');
    node.append(el('small', counts.join(' · ')));
    return node;
  }) : [el('p', '暂无队列记录。', 'hint')]));
}

export {
  refreshDashboard
};
