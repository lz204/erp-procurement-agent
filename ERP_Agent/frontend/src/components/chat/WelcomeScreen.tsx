"use client";

import { CapabilityCard } from "@/lib/types";
import CapabilityCardComponent from "@/components/common/CapabilityCard";

const CARDS: CapabilityCard[] = [
  {
    icon: "chart",
    title: "供应商分析",
    description: "对比原厂/代理/分销商的交期、账期与信用评级",
    prompt: "帮我对所有供应商进行综合分析，生成对比图表",
  },
  {
    icon: "swap",
    title: "替代料推荐",
    description: "停产物料找替代：参数逐项校验，不匹配的不会推荐",
    prompt: "GRM188R71C104KA01D 停产了，有什么能顶上的？",
  },
  {
    icon: "cart",
    title: "采购下单",
    description: "智能创建采购订单，EOL 物料自动拦截，支持审批",
    prompt: "帮我新增一个采购订单",
  },
  {
    icon: "package",
    title: "库存预警",
    description: "实时监控库存水位，及时发现低库存元器件",
    prompt: "查看当前库存预警信息",
  },
  {
    icon: "search",
    title: "元器件查询",
    description: "按料号/封装/生命周期检索，查看结构化参数",
    prompt: "查询所有 EOL 状态的元器件",
  },
  {
    icon: "trending",
    title: "品类分析",
    description: "品类采购占比、物料成本趋势、供应商依赖度",
    prompt: "统计各品类元器件的采购金额占比，生成饼图",
  },
];

interface Props {
  onPromptClick: (prompt: string) => void;
}

export default function WelcomeScreen({ onPromptClick }: Props) {
  return (
    <div className="flex-1 flex flex-col items-center justify-center px-8">
      <div className="max-w-2xl w-full text-center">
        {/* 标题 */}
        <h1 className="text-2xl font-bold text-gray-900 mb-2">
          3C 电子元器件智能采购助手
        </h1>
        <p className="text-sm text-gray-500 mb-8">
          基于 Harness Engineering 架构 — 查料 · 比价 · 替代料推荐 · 下单审批
        </p>

        {/* 功能卡片 */}
        <div className="grid grid-cols-2 gap-4">
          {CARDS.map((card) => (
            <CapabilityCardComponent
              key={card.title}
              card={card}
              onClick={onPromptClick}
            />
          ))}
        </div>
      </div>
    </div>
  );
}
