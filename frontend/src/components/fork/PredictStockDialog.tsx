/**
 * 「模型预测」个股详情弹窗 —— 列表页点代码/名称打开（用户 2026-12-20：原来开新窗口
 * /predict/:code，改成弹窗）。
 *
 * 内容块与独立页共用 ``PredictDetailBody``，不各写一份；这里只负责 Dialog 外壳、
 * 宽度与深色主题（页面本身是暗色，弹窗默认用 --card 会变浅）。
 */
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@panwatch/base-ui/components/ui/dialog'
import { PredictDetailBody, PREDICT_DETAIL_TEXTS_ZH } from './PredictDetailBody'

export interface PredictStockDialogProps {
  /** 要看的股票代码；null 时不渲染内容（关闭态） */
  code: string | null
  open: boolean
  onOpenChange: (open: boolean) => void
}

export function PredictStockDialog({ code, open, onOpenChange }: PredictStockDialogProps) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent
        className="w-[calc(100vw-2rem)] max-w-[880px] border border-cyan-500/20 bg-[#080c16] p-4 text-slate-200 md:p-5"
        data-predict-dialog="1"
        data-predict-dialog-code={code ?? ''}
      >
        <DialogHeader className="sr-only">
          <DialogTitle>{PREDICT_DETAIL_TEXTS_ZH.dialogTitle}</DialogTitle>
          <DialogDescription>{PREDICT_DETAIL_TEXTS_ZH.dialogTitle}</DialogDescription>
        </DialogHeader>
        {code ? <PredictDetailBody code={code} /> : null}
      </DialogContent>
    </Dialog>
  )
}
