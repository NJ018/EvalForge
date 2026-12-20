import type { Metadata } from "next";
import Link from "next/link";
import type { ReactNode } from "react";
import "./globals.css";
import { AccessProvider } from "./access";

export const metadata: Metadata = {
  title: "EvalForge",
  description: "Manage projects and inspect model evaluations.",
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
        <main className="frame"><AccessProvider>{children}</AccessProvider></main>
      </body>
    </html>
  );
}
