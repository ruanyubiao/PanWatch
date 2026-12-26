/**
 * 「模型预测」个股独立页（/predict/:code）—— 分析页那一列的名次链接直接访问。
 *
 * 列表页里点代码/名称现在是**弹窗**（``PredictStockDialog``，用户 2026-12-20），
 * 这条独立页路由保留给外链与旧链接；内容块与弹窗共用 ``PredictDetailBody``。
 */
import { useParams } from 'react-router-dom'
import { PredictDetailBody } from '@/components/fork/PredictDetailBody'

export {
  PREDICT_DETAIL_TEXTS_ZH,
  PredictCurve,
} from '@/components/fork/PredictDetailBody'

export default function ForkPredictDetailPage() {
  const { code = '' } = useParams()
  return (
    <div
      className="min-h-screen bg-[#05080f] px-4 py-6 text-slate-200 md:px-8"
      data-predict-page="detail"
      data-predict-code={code}
    >
      <div className="mx-auto flex max-w-4xl flex-col gap-4">
        <PredictDetailBody code={code} />
      </div>
    </div>
  )
}
