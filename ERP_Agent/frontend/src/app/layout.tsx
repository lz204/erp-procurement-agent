import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "3C 元器件智能采购助手",
  description: "3C 电子元器件采购 Agent — 查料/比价/替代料推荐/下单审批",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="zh-CN" className="h-full antialiased">
      <body className="min-h-full flex flex-col">{children}</body>
    </html>
  );
}
