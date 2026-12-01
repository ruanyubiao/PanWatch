import { Switch } from '@panwatch/base-ui/components/ui/switch'

/**
 * fork：「关注」开关。
 *
 * 用户 2026-12-02 第 4 条：把它从筛选栏里**挪到条件选股按钮前面**，并且和「清空筛选」
 * 互不影响。原来它跟在「全部状态」后面、由筛选栏的 clearAll 一起复位 —— 于是
 * 「只想清掉市场/指标筛选」会顺手把「只看自选」也关掉，等于换个地方看列表。
 *
 * 放在工具条第一行、条件选股左边，理由：它改的是**列表范围**（自选 / 全市场），
 * 和筛选栏里那些「在范围内的细分」不是同一层东西。
 *
 * 默认选中（2026-12-01）：进页面先看自选。常量只在这里定义一处，页面用
 * ``useState(FOLLOWED_ON_BY_DEFAULT)`` 初始化，避免默认值有第二个出处。
 */
export const FOLLOWED_ON_BY_DEFAULT = true

const FOLLOWED_TEXTS_ZH = {
  followed: '关注',
  hint: '只看已关注的股票（自选）',
}

export function FollowedSwitch({
  value,
  onChange,
}: {
  value: boolean
  onChange: (value: boolean) => void
}) {
  return (
    <label
      className="flex h-7 cursor-pointer select-none items-center gap-1.5 pl-1"
      title={FOLLOWED_TEXTS_ZH.hint}
      data-fork-followed-label="1"
    >
      <Switch
        checked={value}
        onCheckedChange={onChange}
        aria-label={FOLLOWED_TEXTS_ZH.followed}
        data-fork-followed-switch="1"
        className="h-4 w-7 data-[state=checked]:bg-primary data-[state=unchecked]:bg-border [&>span]:h-3 [&>span]:w-3 [&>span]:data-[state=checked]:translate-x-[14px] [&>span]:data-[state=unchecked]:translate-x-[2px]"
      />
      <span
        className={`text-[12px] ${
          value
            ? 'text-primary [text-shadow:0_0_6px_rgba(34,211,238,0.55)]'
            : 'text-muted-foreground'
        }`}
      >
        {FOLLOWED_TEXTS_ZH.followed}
      </span>
    </label>
  )
}

export default FollowedSwitch
