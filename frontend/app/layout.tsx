import type { Metadata } from "next";
import Link from "next/link";
import type { ReactNode } from "react";
import "./globals.css";

export const metadata: Metadata = {
  title: "EvalForge · Projects",
  description: "Manage your EvalForge projects.",
};

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en">
      <body>
        <header className="site-header">
          <div className="frame">
            <Link className="brand" href="/">EvalForge</Link>
          </div>
        </header>
        <main className="frame">{children}</main>
      </body>
    </html>
  );
}
