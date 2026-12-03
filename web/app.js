'use strict';

import { groupedTasks, taskGroups } from './task-groups.js';

const el = id => document.getElementById(id);
const categories = ['战斗', '成长', '游历'];
const labels = { idle: '等待开始', running: '扫描中', stopping: '正在停止', completed: '扫描完成', stopped: '已停止', error: '需要检查' };
const busy = value => value === 'running' || value === 'stopping';
let state = { status: 'idle', records: [], warnings: [] };
let selected = -1;
let view = 'heroes';
let selectedGroup = taskGroups[0].id;
let groupIndex = new Map();
let sortByPending = false;
const subgroupOpen = new Map();
const manualOpen = new Map();
let filter = '';
let requestPending = false;
let actionCount = 0;
let undoTask = null;

function node(tag, text, className) {
  const result = document.createElement(tag);
  if (text !== undefined) result.textContent = text;
  if (className) result.className = className;
  return result;
}

function countTasks(record) {
  return Object.values(record['未完成任务'] || {}).reduce((count, rows) => count + rows.length, 0);
}

function renderStatus() {
  const count = state.records.length;
  el('status-label').textContent = labels[state.status] || state.status;
  el('status-dot').className = `status-dot ${state.status}`;
  el('hero-count').textContent = count;
  el('task-count').textContent = state.records.reduce((n, record) => n + countTasks(record), 0);
  el('scan-note').textContent = state.message || '等待开始';
  const readyForReview = state.status === 'completed' && count > 0;
  const noPending = readyForReview && !state.can_refresh;
  el('start-label').textContent = state.can_resume ? '继续扫描' : noPending ? '暂无英灵需要复扫'
    : state.can_refresh || (busy(state.status) && state.mode === 'pending') ? '复扫待办与手动完成' : '开始扫描';
  el('start').disabled = requestPending || busy(state.status) || noPending;
  el('restart').hidden = !state.can_resume && !readyForReview;
  el('restart').disabled = requestPending;
  el('stop').hidden = !busy(state.status);
  el('stop').disabled = requestPending || state.status === 'stopping';
  el('export').hidden = count === 0;
  el('undo-task').disabled = requestPending;
  el('details').querySelectorAll('.task-toggle').forEach(button => { button.disabled = requestPending; });
  const meter = el('scan-progress');
  const refreshing = state.mode === 'pending';
  const total = refreshing ? state.refresh_total : state.roster_count || state.reference_count;
  const progress = refreshing ? total - state.refresh_remaining.length : count;
  meter.hidden = !busy(state.status) && !total;
  if (total) {
    meter.max = Math.max(total, progress);
    meter.value = progress;
    meter.setAttribute('aria-label', refreshing ? `已处理 ${progress}/${total}`
      : `已扫描 ${count}，${state.roster_count ? '可切换名单' : '星图计数'} ${total}`);
    if (refreshing && busy(state.status)) el('scan-note').textContent += ` · 已处理 ${progress}/${total}`;
  } else {
    meter.removeAttribute('value');
    meter.setAttribute('aria-label', '扫描进行中');
  }
  const notes = state.warnings || [];
  el('warnings').hidden = notes.length === 0;
  el('warnings').textContent = notes.join('\n');
}

function matchesName(name) {
  return name.toLowerCase().includes(filter);
}

function listButton(name, badge, pressed) {
  const button = node('button', undefined, 'hero-item');
  button.type = 'button';
  button.setAttribute('aria-pressed', String(pressed));
  button.append(node('span', name), node('span', badge, 'hero-count'));
  return button;
}

function heroButtons() {
  const records = state.records.map((record, index) => ({ record, index, count: countTasks(record) }));
  if (sortByPending) {
    records.sort((a, b) => Number(a.count === 0) - Number(b.count === 0) || a.count - b.count || a.index - b.index);
  }
  const buttons = [];
  for (const { record, index, count } of records) {
    const name = record['英灵'] || '姓名待核对';
    const review = (record['复核提示'] || []).length > 0;
    const manualReview = record['待复扫手动完成'];
    if (!matchesName(name) || (el('pending').checked && !count && !review && !manualReview)) continue;
    const status = manualReview ? ' · 待复扫' : review ? ' · 待核对' : '';
    const button = listButton(name, `${count} 项${status}`, index === selected);
    button.dataset.index = index;
    buttons.push(button);
  }
  return buttons;
}

function groupButtons() {
  groupIndex = groupedTasks(state.records, matchesName);
  return taskGroups.map(group => {
    const rows = [...groupIndex.get(group.id).values()].flat();
    const heroes = new Set(rows.map(row => row.heroIndex)).size;
    const button = listButton(group.label, `${heroes} 名`, group.id === selectedGroup);
    button.dataset.group = group.id;
    return button;
  });
}

function renderSelection() {
  const scroller = el('hero-list');
  const scroll = scroller.scrollTop;
  const showGroups = view === 'groups';
  el('view-heroes').setAttribute('aria-pressed', String(!showGroups));
  el('view-groups').setAttribute('aria-pressed', String(showGroups));
  el('list-title').textContent = showGroups ? '任务分类' : '英灵一览';
  el('sort').hidden = showGroups;
  el('sort').setAttribute('aria-pressed', String(sortByPending));
  el('sort').textContent = sortByPending ? '恢复名单顺序' : '按待办数排序';
  el('pending-label').hidden = showGroups;
  const buttons = showGroups ? groupButtons() : heroButtons();
  scroller.replaceChildren(...buttons);
  scroller.scrollTop = scroll;
  el('list-empty').hidden = buttons.length > 0;
  el('list-empty').textContent = state.records.length ? '没有匹配的英灵。' : '扫描结果会逐名出现在这里。';
  renderDetails();
}

function taskRow(task, completed = false) {
  const row = node('article', undefined, 'task');
  const content = node('div');
  content.append(node('h4', task['任务'] || '任务名待核对'), node('p', task['任务条件'] || '条件待核对'));
  const actions = node('div', undefined, 'task-actions');
  if (task['进度']) {
    const progress = node('span', task['进度'], 'task-progress');
    if (task['扫描进度']) progress.title = `上次扫描 ${task['扫描进度']}`;
    actions.append(progress);
  }
  function addAction(label, operation) {
    const button = node('button', label, 'task-toggle');
    button.type = 'button';
    button.disabled = requestPending;
    button.addEventListener('click', () => changeTask(task, operation));
    actions.append(button);
  }
  if (task.task_id) {
    if (!completed) {
      if (task.manual_kind === 'count') addAction('记 1 次', 'increment');
      else addAction('标记完成', 'complete');
    }
    if (task.manual_counted) addAction('撤销 1 次', 'undo');
    else if (completed) addAction('取消完成', 'undo');
  }
  row.append(content, actions);
  return row;
}

function manualDetails(record) {
  const rows = categories.flatMap(category => (record['手动完成任务']?.[category] || []).map(task => ({ category, task })));
  if (!rows.length) return null;
  const section = node('details', undefined, 'task-group manual-section');
  const hero = record['英灵'];
  section.open = manualOpen.get(hero) ?? false;
  section.addEventListener('toggle', () => {
    if (section.isConnected) manualOpen.set(hero, section.open);
  });
  const summary = node('summary', '手动已完成');
  summary.append(node('span', `${rows.length} 项`));
  section.append(summary);
  for (const { category, task } of rows) {
    const row = taskRow(task, true);
    row.firstElementChild.prepend(node('small', category, 'manual-category'));
    section.append(row);
  }
  return section;
}

function groupDetails(detail) {
  const group = taskGroups.find(item => item.id === selectedGroup);
  const subgroups = groupIndex.get(group.id);
  const rows = [...subgroups.values()].flat();
  const heroCount = new Set(rows.map(row => row.heroIndex)).size;
  const fragments = [node('h2', group.label), node('p', `${heroCount} 名英灵 · ${rows.length} 项待办`, 'subtitle')];
  if (!rows.length) {
    fragments.push(node('p', filter ? '没有匹配的待完成任务。' : '当前记录里没有此类待完成任务。', 'progress-caption'));
    detail.replaceChildren(...fragments);
    return;
  }
  fragments.push(node('p', '每项进度以「已完成 / 目标」显示。', 'progress-caption'));
  const pendingCounts = state.records.map(countTasks);
  const sorted = [...subgroups].sort(([a], [b]) => a.localeCompare(b, 'zh-CN'));
  for (const [name, entries] of sorted) {
    const byHero = new Map();
    for (const entry of entries) {
      if (!byHero.has(entry.heroIndex)) byHero.set(entry.heroIndex, []);
      byHero.get(entry.heroIndex).push(entry);
    }
    const section = node('details', undefined, 'task-group');
    const key = `${group.id}/${name}`;
    section.open = subgroupOpen.get(key) ?? (name === sorted[0][0]);
    section.addEventListener('toggle', () => subgroupOpen.set(key, section.open));
    const summary = node('summary', name);
    summary.append(node('span', `${byHero.size} 名 · ${entries.length} 项`));
    section.append(summary);
    const heroes = [...byHero].sort(([a], [b]) => pendingCounts[a] - pendingCounts[b] || a - b);
    for (const [index, tasks] of heroes) {
      const hero = node('div', undefined, 'group-hero');
      const nameButton = node('button', tasks[0].hero, 'group-hero-name');
      nameButton.type = 'button';
      nameButton.addEventListener('click', () => {
        selected = index;
        switchView('heroes');
      });
      hero.append(nameButton);
      if (state.records[index]['复核提示']?.length) hero.append(node('span', '待核对', 'group-review'));
      hero.append(...tasks.map(entry => taskRow(entry.task)));
      section.append(hero);
    }
    fragments.push(section);
  }
  detail.replaceChildren(...fragments);
}

function renderDetails() {
  const detail = el('details');
  if (view === 'groups') {
    groupDetails(detail);
    return;
  }
  const record = state.records[selected];
  if (!record) {
    const empty = node('div', undefined, 'empty');
    const mark = node('div', undefined, 'empty-mark');
    mark.setAttribute('aria-hidden', 'true');
    mark.append(node('span', '✦'));
    empty.append(mark, node('h2', '待完成任务'), node('p', '扫描后选择英灵查看战斗、成长和游历。', 'subtitle'));
    detail.replaceChildren(empty);
    return;
  }
  const pending = countTasks(record);
  const review = record['待复扫手动完成'] ? ' · 手动完成待复扫' : '';
  const fragments = [node('h2', record['英灵']), node('p', `${pending} 项待完成${review}`, 'subtitle')];
  const notes = record['复核提示'] || [];
  if (notes.length) fragments.push(node('p', notes.join('\n'), 'warning'));
  categories.forEach(category => {
    const section = node('section', undefined, 'category');
    const header = node('header', undefined, 'category-head');
    const value = record['页底目标']?.[category];
    const rows = record['未完成任务']?.[category];
    header.append(node('h3', category), node('small', value ? `游戏目标 ${value}` : '目标待核对'));
    section.append(header);
    if (!rows?.length) {
      section.append(node('small', rows && value && !notes.some(note => note.startsWith(category)) ? '暂无待完成任务' : '任务状态待核对'));
    }
    section.append(...(rows || []).map(task => taskRow(task)));
    fragments.push(section);
  });
  const manual = manualDetails(record);
  if (manual) fragments.push(manual);
  detail.replaceChildren(...fragments);
}

function apply(next) {
  const newScan = state.scan_id !== next.scan_id;
  const changed = newScan || state.records.length !== next.records.length
    || state.records_version !== next.records_version;
  if (newScan && next.mode !== 'pending') selected = -1;
  if (newScan && undoTask) hideTaskFeedback();
  state = next;
  if (selected < 0 && state.records.length) selected = 0;
  renderStatus();
  if (changed) renderSelection();
}

async function poll() {
  const version = actionCount;
  try {
    const response = await fetch('/api/status', { cache: 'no-store' });
    if (!response.ok) throw new Error('无法读取扫描状态。');
    const next = await response.json();
    if (!requestPending && version === actionCount) apply(next);
  } catch (error) {
    el('scan-note').textContent = error.message;
    el('status-label').textContent = '本机服务未连接';
  } finally {
    setTimeout(poll, 1150);
  }
}

async function action(path, payload) {
  if (requestPending) return { ok: false };
  requestPending = true;
  actionCount += 1;
  renderStatus();
  let message, ok = false;
  try {
    const options = { method: 'POST', headers: { 'Content-Type': 'application/json' } };
    if (payload) options.body = JSON.stringify(payload);
    const response = await fetch(`/api/${path}`, options);
    const next = await response.json();
    ok = response.ok;
    if (ok || response.status === 409) apply(next.state || next);
    if (!ok) message = next.message;
  } catch {
    message = '无法连接本机扫描服务。';
  } finally {
    requestPending = false;
    renderStatus();
    if (message && !payload) el('scan-note').textContent = message;
  }
  return { ok, message };
}

function showTaskFeedback(message, task = null) {
  undoTask = task;
  el('undo-task').hidden = !task;
  if (task) el('undo-task').textContent = task.manual_counted ? '撤销 1 次' : '取消完成';
  el('task-feedback').hidden = false;
  el('task-feedback-text').textContent = message;
}

function hideTaskFeedback() {
  undoTask = null;
  el('task-feedback').hidden = true;
  el('task-feedback-text').textContent = '';
}

function findTask(key) {
  for (const record of state.records) {
    for (const groups of [record['未完成任务'], record['手动完成任务']]) {
      const task = Object.values(groups || {}).flat().find(row => row.task_id === key);
      if (task) return task;
    }
  }
}

async function changeTask(task, operation) {
  const scanId = state.scan_id;
  const { ok, message } = await action(`tasks/${operation}`,
    { scan_id: scanId, task_id: task.task_id, progress: task['进度'] });
  if (ok) {
    const title = task['任务'] || '该任务';
    const updated = scanId === state.scan_id ? findTask(task.task_id) : null;
    if (operation === 'undo') {
      showTaskFeedback(`${title} · ${task.manual_counted ? '已撤销 1 次' : '已取消完成'}`);
    } else {
      const feedback = operation === 'increment' ? `已记 1 次（${updated?.['进度'] || '进度已更新'}）` : '已标记完成';
      showTaskFeedback(`${title} · ${feedback}`, updated);
    }
  } else if (message) {
    showTaskFeedback(message);
  }
}

function switchView(next) {
  view = next;
  el('hero-list').scrollTop = 0;
  renderSelection();
}

el('start').addEventListener('click', () => action(state.can_resume ? 'resume' : state.can_refresh ? 'refresh' : 'start'));
el('restart').addEventListener('click', () => action('start'));
el('stop').addEventListener('click', () => action('stop'));
el('undo-task').addEventListener('click', () => {
  if (undoTask) changeTask(undoTask, 'undo');
});
el('dismiss-task-feedback').addEventListener('click', hideTaskFeedback);
el('search').addEventListener('input', event => {
  filter = event.target.value.trim().toLowerCase();
  renderSelection();
});
el('pending').addEventListener('change', renderSelection);
el('sort').addEventListener('click', () => {
  sortByPending = !sortByPending;
  el('hero-list').scrollTop = 0;
  renderSelection();
});
el('view-heroes').addEventListener('click', () => switchView('heroes'));
el('view-groups').addEventListener('click', () => switchView('groups'));
el('hero-list').addEventListener('click', event => {
  const button = event.target.closest('button');
  if (!button) return;
  if (view === 'groups') selectedGroup = button.dataset.group;
  else selected = Number(button.dataset.index);
  el('hero-list').querySelectorAll('button').forEach(item => item.setAttribute('aria-pressed', String(item === button)));
  renderDetails();
});
renderSelection();
poll();
