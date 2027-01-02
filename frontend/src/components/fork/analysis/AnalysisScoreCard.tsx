/**
 * 评分卡。两种口径并存，靠 ``perf`` 有没有值区分（用户 2026-12-01）：
 *
 * * 新版（给了 ``perf``）：**一个分数** = 期望值 E × 10，配 p / W / L / n。
 *   0 = 不赚不赔、负分照实显示，量纲不封顶（实测有 285 分、也有 −32 分）。
 * * 老版（只给 ``train`` / ``test``）：0-100 分，50 = 和随机一样，只在历史任务里出现。
 *
 * 配色必须跟着口径走：老口径的 85/70/60 阈值套到新口径上，会把 0 分（不赚不赔）
 * 涂成红色、把 16 分涂成优秀，所以新口径一律按**正负号**上色，不设「优秀线」。
 */

import type { Perf20 } from '@/lib/analysis-api'

export const ANALYSIS_SCORE_TEXTS_ZH = {
  train: '推理评分',
  test: '验证评分',
  single: '评分',
  /** 新版单分数（2026-12-01）：一个数，0 = 不赚不赔 */
  newScore: '分数',
  expectancy: '期望',
  scaleNew: '分数 = 期望值 × 10（20 日到期收益）· 0 = 不赚不赔 · 负分照实显示',
  pending: '跑完才有分数',
  scale: '50 = 和随机买入一样 · 每多 5 分 = 多 1pp · 60 = 比随机好 2pp（能用）· 85 = 好 7pp',
  verdict: '综合判断',
  lower: (value: number) => `超额下界 ${value}pp`,
  window: (days: number) => `最优 ${days} 日`,
  caps: '封顶原因',
}

export const SCORE_VERDICTS_ZH: Record<string, string> = {
  pass: '可以用',
  watch: '观察',
  fragile: '像过拟合',
  fail: '不可用',
  unknown: '说不清',
}

export function scoreTone(score: number | null | undefined): string {
  if (score == null) return 'border-border/60 text-muted-foreground'
  if (score >= 85) return 'border-emerald-500/50 bg-emerald-500/10 text-emerald-500'
  if (score >= 70) return 'border-sky-500/50 bg-sky-500/10 text-sky-500'
  if (score >= 60) return 'border-amber-500/50 bg-amber-500/10 text-amber-500'
  return 'border-destructive/40 bg-destructive/10 text-destructive'
}

/**
 * 新口径（E × 10）的配色：只看正负号，不设优秀线。
 *
 * 为什么不能沿用上面那套阈值：新口径下 0 分是「不赚不赔」、−32 分是「做多会亏」、
 * 285 分是「每笔平均 +28.5%」，三者不是同一个量纲上的 0/60/85。用老阈值会把
 * 0 分涂成红色（像坏条件）、把 16 分涂成优秀（其实只比不赚不赔好一点）。
 */
export function scoreToneSign(score: number | null | undefined): string {
  if (score == null) return 'border-border/60 text-muted-foreground'
  if (score < 0) return 'border-destructive/40 bg-destructive/10 text-destructive'
  if (score === 0) return 'border-border/60 text-muted-foreground'
  return 'border-emerald-500/50 bg-emerald-500/10 text-emerald-500'
}

function ScoreBox({
  label,
  score,
  grade,
  hint,
  sign = false,
}: {
  label: string
  score: number | null | undefined
  grade?: string
  hint?: string
  /** 新口径（E × 10）：按正负号上色，见 ``scoreToneSign`` */
  sign?: boolean
}) {
  const value = score == null ? '—' : Math.round(score * 10) / 10
  return (
    <div
      className={`flex min-w-[132px] flex-col rounded-lg border px-3 py-2 ${sign ? scoreToneSign(score) : scoreTone(score)}`}
      data-fork-score={label}
    >
      <span className="text-[10px] uppercase tracking-wide opacity-80">{label}</span>
      <span className="flex items-baseline gap-1">
        <span className="text-[26px] font-semibold leading-none">{value}</span>
        {grade && <span className="text-[11px] opacity-80">{grade}</span>}
      </span>
      {hint && <span className="mt-0.5 text-[10px] text-muted-foreground">{hint}</span>}
    </div>
  )
}

export interface AnalysisScoreCardProps {
  train?: number | null
  test?: number | null
  trainGrade?: string | null
  verdict?: { verdict?: string; text?: string; score?: number | null } | null
  trainHint?: string
  testHint?: string
  compact?: boolean
  /**
   * 新版单分数（用户 2026-12-01）：给了就只画这一张「分数」卡，
   * 分数 = 期望值 × 10，0 = 不赚不赔；下面一行给 p / W / L / 样本。
   * 不给（老任务、条件推理）就沿用原来的两段分显示。
   */
  perf?: Perf20 | null
}

export function AnalysisScoreCard({
  train,
  test,
  trainGrade,
  verdict,
  trainHint,
  testHint,
  compact = false,
  perf = null,
}: AnalysisScoreCardProps) {
  const T = ANALYSIS_SCORE_TEXTS_ZH
  const label = verdict?.verdict ? SCORE_VERDICTS_ZH[verdict.verdict] ?? verdict.verdict : null
  // 新版口径优先：一个分数、四数并列，不再区分推理段 / 测试段
  if (perf) {
    const hint = `${perf.p.toFixed(1)}% 胜率 · 均盈 ${perf.avg_win == null ? '—' : `+${perf.avg_win.toFixed(2)}%`}`
      + ` · 均亏 ${perf.avg_loss == null ? '—' : `-${perf.avg_loss.toFixed(2)}%`} · ${perf.n} 笔`
    return (
      <div className="rounded-lg border border-border/60 bg-accent/10 p-3" data-fork-analysis-scores>
        <div className="flex flex-wrap items-stretch gap-2">
          <ScoreBox label={T.newScore} score={perf.score} hint={hint} sign />
          <div className="flex min-w-[180px] flex-1 flex-col justify-center gap-0.5 text-[11px]">
            <p>
              <span className="text-muted-foreground">{T.expectancy}：</span>
              <span className={perf.expectancy > 0 ? 'font-medium text-emerald-600' : 'font-medium text-rose-600'}>
                {`${perf.expectancy > 0 ? '+' : ''}${perf.expectancy.toFixed(2)}%`}
              </span>
            </p>
            {!compact && <p className="text-[10px] text-muted-foreground">{T.scaleNew}</p>}
          </div>
        </div>
      </div>
    )
  }
  // 用户 2026-11-04 第 1 条：分析任务只剩一段（不再有测试段），所以只画一张卡；
  // 有条件推理的老任务仍然有两段，照样两张。
  const single = test == null
  return (
    <div className="rounded-lg border border-border/60 bg-accent/10 p-3" data-fork-analysis-scores>
      <div className="flex flex-wrap items-stretch gap-2">
        <ScoreBox label={single ? T.single : T.train} score={train} grade={trainGrade ?? undefined}
                  hint={trainHint} />
        {!single && <ScoreBox label={T.test} score={test} grade={undefined} hint={testHint} />}
        <div className="flex min-w-[180px] flex-1 flex-col justify-center gap-0.5 text-[11px]">
          {label && (
            <p>
              <span className="text-muted-foreground">{T.verdict}：</span>
              <span className="font-medium">{label}</span>
              {verdict?.text ? <span className="text-muted-foreground"> · {verdict.text}</span> : null}
            </p>
          )}
          {!compact && <p className="text-[10px] text-muted-foreground">{T.scale}</p>}
          {train == null && test == null && (
            <p className="text-[10px] text-muted-foreground">{T.pending}</p>
          )}
        </div>
      </div>
    </div>
  )
}
