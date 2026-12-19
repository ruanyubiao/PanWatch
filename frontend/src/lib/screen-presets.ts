/**
 * 条件选股「已保存条件」的前端调用与名字规则（用户反馈 2026-10-20 第 1 / 2 条）。
 *
 * 名字是条件库（``panwatch.screen_preset.name``）里的唯一键，不是文件名 —— 条件
 * 从 2026-11-29 起只存库、不落本地文件。名字的校验必须与后端
 * ``fork_screen/presets.py`` 逐条对齐：长度按**字符**算（中文一个字算一个），
 * 只禁会被当成路径的字符（条件名还会被拿去当分析任务目录名）。前端先拦一遍是为了
 * 在输入框旁边立刻给出提示，不是为了替代后端校验。
 *
 * 保存走 ``POST /api/stocks/screen/presets``：存的是**整个请求**（窗口 / 市场 /
 * 市值 / 条件树），所以「编辑」能把弹窗原样填回去。
 */
import { fetchAPI } from '@panwatch/api'
import type { ScreenRequest } from '@/lib/screen-rule'

/** 名字长度上限（字符）。与后端 ``presets.NAME_MAX_LEN`` 保持一致。
 *  2026-11-02 从 10 放到 32：推理保存的条件要带两个评分（``xg-999-778`` 就 10 个字）。 */
export const PRESET_NAME_MAX = 32

/** 文件名里不允许出现的字符（与后端 ``_FORBIDDEN_CHARS`` 一致）。 */
const FORBIDDEN_CHARS = /[\\/:*?"<>|\u0000-\u001f]/

export const SCREEN_PRESET_TEXTS_ZH = {
  save: '保存条件',
  /** 条件选股弹窗底部那颗「保存」：没保存过 → 弹名字输入框；已保存过 → 直接覆盖原文件。
   *  文案始终是「保存」（用户要求：所有状态下都叫保存）。 */
  dialogSave: '保存',
  saveTitle: '保存条件',
  saveDescription: '保存后可在「已保存条件」下拉里选出来复用或编辑。名字同时是服务器上的文件名。',
  nameLabel: '条件名称',
  namePlaceholder: '最多 32 个字符',
  nameCounter: (used: number) => `${used}/${PRESET_NAME_MAX}`,
  nameRequired: '请输入条件名称',
  nameTooLong: `名称最多 ${PRESET_NAME_MAX} 个字符`,
  nameForbidden: '名称不能包含 / \\ : * ? " < > | 等字符',
  nameDot: '名称不能以 . 开头或结尾',
  overwriteTitle: '覆盖条件',
  overwriteConfirm: (name: string) => `已存在同名条件「${name}」，覆盖它？`,
  confirm: '确定',
  cancel: '取消',
  saved: (name: string) => `已保存条件「${name}」`,
  saveFailed: (message: string) => `保存条件失败：${message}`,
  deleted: (name: string) => `已删除条件「${name}」`,
  deleteFailed: (message: string) => `删除条件失败：${message}`,
  deleteTitle: '删除条件',
  deleteConfirm: (name: string) => `删除已保存的条件「${name}」？删掉后不可恢复。`,
  delete: '删除',
  /** 没保存过的条件不能删：按钮禁用 + 悬停说明原因 */
  deleteDisabled: '当前条件还没有保存过，没有可删除的文件',
  menuPlaceholder: '已保存条件',
  menuEmpty: '暂无已保存条件',
  menuLabel: '已保存条件',
  /**
   * 条件选股弹窗标题下的「选股条件」选择器（用户 2026-11-04：原来挂在分析页
   * 工具条上的下拉搬进弹窗，编辑按钮去掉 —— 选一个就把内容填进来，本身就是编辑）。
   */
  pickerLabel: '选股条件',
  pickerPlaceholder: '请选择条件',
  pickerClear: '清除选择，回到新增条件',
  editingPreset: (name: string) => `正在编辑已保存条件「${name}」：改完点「开始选股」查看结果。`,
  summary: (name: string) => `「${name}」`,
  loadFailed: (message: string) => `读取已保存条件失败：${message}`,
  /** 条件列表里「分数」列的空值（名字没带评分后缀）。 */
  scoreNone: '—',
  /** 「复制」后的提示：内容装进草稿，但还没保存。 */
  copied: (name: string) => `已复制「${name}」，改个名字保存就是新条件。`,
}

export interface ScreenPreset {
  /** 条件名（条件库里的唯一键，不含分数） */
  name: string
  /** 保存时间（ISO）；老数据可能没有 */
  saved_at: string | null
  request: ScreenRequest
  /**
   * 单分数（新口径：0 = 与随机买相同，负分 = 跑不过随机）。
   * `null` = 还没评分 —— 不是 0 分，列表里显示「—」，不当合格也不当不合格。
   */
  score?: number | null
  /** 这个分数算出来的时间（ISO）；未评分时为空 */
  score_at?: string | null
  /**
   * 胜率百分数（``60`` = 命中里 60% 持有到期为正）。
   * 与「分数」是两个维度：分数说「平均每笔拿到多少」，胜率说「多久赢一次」。
   */
  prob?: number | null
  /** 平均盈利（百分数，``33.31`` = 盈利样本平均 +33.31%） */
  avg_win?: number | null
  /** 平均亏损（百分数，``8.38`` = 亏损样本平均 −8.38%） */
  avg_loss?: number | null
  /** 期望值 E = p×W − (1−p)×L（百分数）；分数就是 E×10 */
  expectancy?: number | null
  /** 命中样本数（持到到期、能算出收益的笔数） */
  signals?: number | null
  /** 三条门槛（p≥60、n≥300、E>0）是否同时满足；由后端算，前端不复制门槛 */
  keep?: boolean
  /**
   * 分档口径的判定（2026-12-09）：``admit`` 合格 / ``hold`` 待观察（迟滞带，
   * 不新收也不删）/ ``drop`` 该删 / ``unknown`` 没评分或判不出档位。
   * **删除只看 drop**，所以 hold 不能显示成不合格。
   */
  verdict?: 'admit' | 'hold' | 'drop' | 'unknown'
  /** 判出来的市值档位（小盘/中盘/大盘/超大盘）；判不出是 null */
  tier?: string | null
  /** 胜率相对本档基准的百分点差（``+1.6`` = 比本档随机高 1.6 个百分点） */
  rel_pp?: number | null
  /**
   * 出身：``manual``（手写）/ ``search``（搜索器产出）/ ``analog``（历史曲线对照）
   * / ``import``（备份导入）。**只记录来源，人工修改不会改写它。**
   */
  source?: string | null
  /**
   * 机器产出的条件最后一次被人工修改的时间（ISO）。
   * 非空 = 「自动搜索出来的，我又手动改过」—— 这种条件出身仍是 search，
   * 但页面显示成「搜索·改」，因为它和纯搜索产物不是一回事。
   */
  edited_at?: string | null
  /** 这条是不是正在后台打分 */
  in_progress?: boolean
}

/** 名字的校验结果：``null`` 表示可用，否则是给人看的错误文案。 */
export function presetNameError(raw: string): string | null {
  const name = raw.trim()
  if (!name) return SCREEN_PRESET_TEXTS_ZH.nameRequired
  // 按字符数算：``[...name]`` 而不是 ``name.length``，避免代理对被拆开数
  if ([...name].length > PRESET_NAME_MAX) return SCREEN_PRESET_TEXTS_ZH.nameTooLong
  if (FORBIDDEN_CHARS.test(name)) return SCREEN_PRESET_TEXTS_ZH.nameForbidden
  if (name.startsWith('.') || name.endsWith('.')) return SCREEN_PRESET_TEXTS_ZH.nameDot
  return null
}

/** 名字最长能输入的字符数（输入框 maxLength 用，中文一个字算一个）。 */
export function presetNameMaxLength(): number {
  return PRESET_NAME_MAX
}

export async function listPresets(signal?: AbortSignal): Promise<ScreenPreset[]> {
  const data = await fetchAPI<{ items: ScreenPreset[] }>('/stocks/screen/presets', { signal })
  return (data?.items ?? []).filter(item => Boolean(item?.name && item?.request))
}

export async function savePreset(
  name: string,
  request: ScreenRequest,
  overwrite = false,
): Promise<ScreenPreset> {
  const data = await fetchAPI<{ item: ScreenPreset }>('/stocks/screen/presets', {
    method: 'POST',
    body: JSON.stringify({ name: name.trim(), request, overwrite }),
  })
  return data.item
}

export async function deletePreset(name: string): Promise<void> {
  await fetchAPI<{ deleted: string }>(`/stocks/screen/presets/${encodeURIComponent(name)}`, {
    method: 'DELETE',
  })
}

/** 打分任务的状态（``running`` / ``done`` / ``failed`` / ``idle``）。 */
export interface ScoreJob {
  name?: string
  state: 'idle' | 'running' | 'done' | 'failed' | 'started' | 'busy'
  message?: string
  started_at?: string | null
  finished_at?: string | null
}

/**
 * 给一条条件排一次打分（后台跑，接口立刻返回）。
 *
 * 同一条已经在算 → ``state='running'``；已有别的条件在算 → ``state='busy'``。
 * 两种情况都不会重复起进程 —— 用户 2026-11-30：已经算了要给提示，不要重复计算。
 */
export async function scorePreset(name: string): Promise<ScoreJob> {
  return fetchAPI<ScoreJob>(`/stocks/screen/presets/${encodeURIComponent(name)}/score`, {
    method: 'POST',
  })
}

/** 所有打分任务的状态（列表页轮询用，一次拿全）。 */
export async function listScoreJobs(): Promise<Record<string, ScoreJob>> {
  const data = await fetchAPI<{ jobs: Record<string, ScoreJob> }>(
    '/stocks/screen/presets/score-jobs',
  )
  return data?.jobs ?? {}
}
