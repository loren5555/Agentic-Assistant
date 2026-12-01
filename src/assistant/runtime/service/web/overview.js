import {renderActivity} from './heatmaps.js';
import {renderUsage} from './usage.js';
// Real execution and scheduling summaries for the operations landing page.
import {
  $,
  el,
  button,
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
  idle: '还没有生成推荐。在 Notion Ideas 勾选 Daily Paper Watch，填写 Public Paper Topic 和待解问题。',
  no_topics: '还没有可跟踪的问题。在进行中的 Idea 勾选 Daily Paper Watch，填写 Public Paper Topic 和待解问题。',
  no_matches: '这期没有找到值得推荐的新论文。',
  unavailable: '这期未能完成论文推荐。'
};

const focusedFailures = {
  ideas: 'Notion Ideas', aminer: 'AMiner', arxiv: 'arXiv',
  evidence: '论文原文读取', assessment: '论文筛选', storage: '本地推荐记录', workflow: '推荐流程'
};

function focusedLink(text, href, className) {
  const link = el('a', text, className);
  if (/^https?:\/\//i.test(href)) {
    link.href = href;
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
  }
  return link;
}

function renderFocused(edition = {status: 'idle'}) {
  $('focused-date').textContent = edition.day ? `${edition.day}${edition.stale ? ' · 往期' : ''}` : '';
  const content = [];
  if (focusedStates[edition.status]) content.push(el('p', focusedStates[edition.status], 'hint'));
  const failures = (edition.failures || []).map(source => focusedFailures[source]).filter(Boolean);
  if (failures.length) content.push(el('p', `${failures.join('、')}出现异常，本期结果可能不完整。`, 'hint focused-failure'));
  if (edition.failures?.includes('aminer') && edition.papers?.some(paper => paper.search_source === 'arxiv')) {
    content.push(el('p', '本期含 arXiv 补充结果。', 'hint'));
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
  if (!edition.papers?.length && edition.ideas?.length) {
    const ideas = el('div', undefined, 'focused-paper-actions');
    ideas.append(...edition.ideas.map(idea => focusedLink(`Idea · ${idea.title}`, idea.url, 'text-link')));
    content.push(ideas);
  }
  $('focused-list').replaceChildren(...content);
}

async function refreshDashboard() {
  const data = await api('/panel/overview');
  renderFocused(data.focused_papers);
  const decisions = data.resolutions || [];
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
  $('home-completed').textContent = '已完成 ' + (counts.SUCCESS || 0) + ' 次 · 查看记录 →';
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
