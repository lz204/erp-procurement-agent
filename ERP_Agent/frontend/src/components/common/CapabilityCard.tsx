"use client";

import {
  BarChart3,
  Repeat,
  ShoppingCart,
  Package,
  Search,
  TrendingUp,
} from "lucide-react";
import type { CapabilityCard as CardType, CapabilityIcon } from "@/lib/types";

const ICONS: Record<CapabilityIcon, typeof BarChart3> = {
  chart: BarChart3,
  swap: Repeat,
  cart: ShoppingCart,
  package: Package,
  search: Search,
  trending: TrendingUp,
};

interface Props {
  card: CardType;
  onClick: (prompt: string) => void;
}

export default function CapabilityCard({ card, onClick }: Props) {
  const Icon = ICONS[card.icon] ?? BarChart3;

  return (
    <button
      onClick={() => onClick(card.prompt)}
      className="flex flex-col items-start gap-2 p-4 bg-white border border-gray-200 rounded-xl hover:border-blue-300 hover:shadow-md transition-all text-left group"
    >
      <span className="p-1.5 rounded-lg bg-blue-50 text-blue-600 group-hover:bg-blue-100 transition-colors">
        <Icon size={18} strokeWidth={2} />
      </span>
      <span className="text-sm font-medium text-gray-800 group-hover:text-blue-600 transition-colors">
        {card.title}
      </span>
      <span className="text-xs text-gray-500 leading-relaxed">
        {card.description}
      </span>
    </button>
  );
}
