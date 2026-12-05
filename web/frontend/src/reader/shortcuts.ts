export const readerShortcutGroups = [
  {
    label: '翻页与章节',
    shortcuts: [
      { action: 'left', keys: ['ArrowLeft'], label: '向左翻页 / 横向卷轴后退' },
      { action: 'right', keys: ['ArrowRight'], label: '向右翻页 / 横向卷轴前进' },
      { action: 'back', keys: ['ArrowUp', 'K', 'PageUp'], label: '上一页 / 纵向卷轴后退' },
      { action: 'forward', keys: ['ArrowDown', 'J', 'PageDown'], label: '下一页 / 纵向卷轴前进' },
      { action: 'scrollBack', keys: ['W'], label: '纵向卷轴后退' },
      { action: 'scrollForward', keys: ['S'], label: '纵向卷轴前进' },
      { action: 'backSpace', keys: ['Shift+Space'], label: '上一页 / 卷轴后退' },
      { action: 'forwardSpace', keys: ['Space'], label: '下一页 / 卷轴前进' },
      { action: 'previousPage', keys: [','], label: '跳到上一页（卷轴也可用）' },
      { action: 'nextPage', keys: ['.'], label: '跳到下一页（卷轴也可用）' },
      { action: 'firstPage', keys: ['Home'], label: '跳到本章首页' },
      { action: 'lastPage', keys: ['End'], label: '跳到本章末页' },
      { action: 'progress', keys: ['P'], label: '聚焦页码滑块，再用方向键选页' },
      { action: 'previousChapter', keys: ['Shift+ArrowUp'], label: '上一章' },
      { action: 'nextChapter', keys: ['Shift+ArrowDown'], label: '下一章' },
      { action: 'chapters', keys: ['C'], label: '打开 / 关闭章节目录' },
    ],
  },
  {
    label: '阅读布局',
    shortcuts: [
      { action: 'cycleMode', keys: ['M'], label: '循环切换单页、双页、卷轴' },
      { action: 'single', keys: ['1'], label: '单页模式' },
      { action: 'spread', keys: ['2'], label: '双页模式' },
      { action: 'scroll', keys: ['3'], label: '卷轴模式' },
      { action: 'direction', keys: ['D'], label: '切换左翻 / 右翻（影响左右方向键）' },
      { action: 'cover', keys: ['O'], label: '封面单置（双页）' },
      { action: 'seamless', keys: ['G'], label: '无缝拼接（卷轴）' },
      { action: 'cycleFit', keys: ['F'], label: '循环切换适屏方式 / 重置卷轴宽度' },
      { action: 'fitContain', keys: ['4'], label: '适合窗口（单页 / 双页）' },
      { action: 'fitWidth', keys: ['5'], label: '适宽（单页 / 双页）' },
      { action: 'fitHeight', keys: ['6'], label: '适高（单页 / 双页）' },
      { action: 'fitFull', keys: ['7'], label: '原始尺寸 1:1（单页 / 双页）' },
      { action: 'zoomOut', keys: ['-', '_'], label: '缩小 / 收窄卷轴' },
      { action: 'zoomIn', keys: ['=', '+'], label: '放大 / 拓宽卷轴' },
      { action: 'resetZoom', keys: ['0'], label: '重置缩放或卷轴宽度至 100%' },
      { action: 'toggleZoom', keys: ['Z'], label: '切换 100% / 200%（单页 / 双页）' },
      { action: 'panUp', keys: ['Shift+W'], label: '向上查看超出窗口的画面（单页 / 双页）' },
      { action: 'panDown', keys: ['Shift+S'], label: '向下查看超出窗口的画面（单页 / 双页）' },
      { action: 'panLeft', keys: ['Shift+A'], label: '向左查看超出窗口的画面（单页 / 双页）' },
      { action: 'panRight', keys: ['Shift+D'], label: '向右查看超出窗口的画面（单页 / 双页）' },
      { action: 'rotateRight', keys: ['R'], label: '顺时针旋转 90°' },
      { action: 'rotateLeft', keys: ['Shift+R'], label: '逆时针旋转 90°' },
    ],
  },
  {
    label: '界面与作品',
    shortcuts: [
      { action: 'settings', keys: ['?'], label: '打开 / 关闭阅读设置与快捷键说明' },
      { action: 'hud', keys: ['H'], label: '显示 / 隐藏工具栏' },
      { action: 'autoHide', keys: ['A'], label: '切换自动隐藏工具栏' },
      { action: 'hairline', keys: ['I'], label: '显示 / 隐藏底部进度细线' },
      { action: 'canvas', keys: ['B'], label: '循环切换画布底色' },
      { action: 'fullscreen', keys: ['V'], label: '进入 / 退出全屏' },
      { action: 'more', keys: ['U'], label: '打开 / 关闭更多操作' },
      { action: 'download', keys: ['L'], label: '下载当前章节（在线作品）' },
      { action: 'random', keys: ['N'], label: '随机打开下一本作品' },
      { action: 'detail', keys: ['T'], label: '查看作品详情（有详情页时）' },
      { action: 'retry', keys: ['X'], label: '重试当前页或章节的加载错误' },
      { action: 'delete', keys: ['Shift+Delete'], label: '打开删除确认（本地藏书）' },
      { action: 'exit', keys: ['Escape'], label: '关闭面板 / 退出全屏 / 离开阅读器' },
    ],
  },
] as const;

export type ReaderShortcutAction = (typeof readerShortcutGroups)[number]['shortcuts'][number]['action'];

const actionsByKey = new Map<string, ReaderShortcutAction>();
for (const group of readerShortcutGroups) {
  for (const { action, keys } of group.shortcuts) {
    for (const key of keys) actionsByKey.set(key, action);
  }
}

export function getReaderShortcut(event: KeyboardEvent): ReaderShortcutAction | undefined {
  const { key } = event;
  if (key === '/' && event.shiftKey) return actionsByKey.get('?');
  // '?' and other punctuation already include the effect of Shift.
  if (key.length === 1 && key !== ' ' && key.toUpperCase() === key.toLowerCase()) {
    return actionsByKey.get(key);
  }
  const name = key === ' ' ? 'Space' : key.length === 1 ? key.toUpperCase() : key;
  return actionsByKey.get(event.shiftKey ? `Shift+${name}` : name);
}

const keyLabels: Record<string, string> = {
  ArrowLeft: '←',
  ArrowRight: '→',
  ArrowUp: '↑',
  ArrowDown: '↓',
  Escape: 'Esc',
};

export function formatReaderShortcut(key: string): string {
  const parts = key.startsWith('Shift+') ? ['Shift', key.slice(6)] : [key];
  return parts.map((part) => keyLabels[part] || part).join('+');
}
