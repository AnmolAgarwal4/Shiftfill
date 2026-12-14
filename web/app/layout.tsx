import type { Metadata } from "next";
import { Suspense } from "react";
import { Nav } from "@/components/nav";
import "./globals.css";

export const metadata: Metadata = {
  title: "ShiftFill — coordinator dashboard",
  description: "AI agent that fills home-care shifts when a caregiver calls off.",
};

export default function RootLayout({ children }: LayoutProps<"/">) {
  return (
    <html lang="en" className="h-full antialiased">
      <body className="min-h-full bg-slate-50 text-slate-900">
        <Suspense fallback={<div className="h-[53px] border-b border-slate-200 bg-white" />}>
          <Nav />
        </Suspense>
        <main className="mx-auto w-full max-w-6xl px-4 py-6">{children}</main>
      </body>
    </html>
  );
}
