export const taskGroups = Object.freeze([
  { id: 'commission-names', label: '山河志' },
  { id: 'commissions', label: '山河志委托任务' },
  { id: 'souls', label: '形外三魂系列' },
  { id: 'arena', label: '幻境' },
  { id: 'elements', label: '创命' },
]);

function compact(text) {
  return (text || '').normalize('NFKC').replace(/\s+/g, '').replace(/[•・]/g, '·');
}

function commissionName(detail) {
  const route = detail.match(/^星耀行商[·:：-]?([\p{Script=Han}]+)/u);
  if (route) return `星耀行商·${route[1]}`;
  const named = detail.match(/^([\p{Script=Han}]+?(?:行商|矿山))/u);
  return named ? named[1] : detail;
}

export function classifyTask(task) {
  const title = compact(task['任务']);
  const condition = compact(task['任务条件']);
  if (condition.includes('形外三魂') || /^山河不[复夏]·三魂/u.test(title)) {
    return ['souls', '形外三魂系列'];
  }
  if (/幻[境镜]/u.test(condition) || title === '镜花水月') {
    return ['arena', '幻境'];
  }
  if (condition.includes('创命之间') || title.startsWith('老命要紧')) {
    const element = condition.match(/创命之间[·:：-]?([冰火炎雷光暗幽神])/u)
      || title.match(/老命要紧[·:：-]([冰火炎雷光暗幽神])/u);
    return ['elements', element ? `创命之间·${element[1]}` : '创命之间'];
  }
  const named = condition.match(/山河志(?:委托)?[-–—:：·]+([^，。；]+)/u);
  if (named && named[1] !== '委托任务') return ['commission-names', commissionName(named[1])];

  if (condition.includes('委托任务') && (condition.includes('山河志') || /^山河不[复夏]/u.test(title))) {
    return ['commissions', condition.includes('化相石') ? '神兵·化相石系列' : '累计委托次数'];
  }
  return null;
}

export function groupedTasks(records, matchesName) {
  const index = new Map(taskGroups.map(group => [group.id, new Map()]));
  records.forEach((record, heroIndex) => {
    const hero = record['英灵'] || '姓名待核对';
    if (!matchesName(hero)) return;
    Object.values(record['未完成任务'] || {}).forEach(rows => {
      rows.forEach(task => {
        const match = classifyTask(task);
        if (!match) return;
        const [group, name] = match;
        const subgroups = index.get(group);
        if (!subgroups.has(name)) subgroups.set(name, []);
        subgroups.get(name).push({ hero, heroIndex, task });
      });
    });
  });
  return index;
}
