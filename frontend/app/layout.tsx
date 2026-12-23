import type { Metadata, Viewport } from "next";
import BottomNav from "@/components/BottomNav";
import SwRegister from "@/components/SwRegister";
import TopBar from "@/components/TopBar";
import "./globals.css";
import "./mobile.css";

export const metadata: Metadata = {
  title: "TradeBot",
  description: "Paper trading bot for NIFTY and BANKNIFTY futures and options",
  manifest: "/manifest.webmanifest",
  icons: { icon: "/icon.svg", apple: "/apple-touch-icon.png" },
  appleWebApp: { capable: true, title: "TradeBot", statusBarStyle: "default" },
};

export const viewport: Viewport = {
  width: "device-width",
  initialScale: 1,
  viewportFit: "cover",
  themeColor: "#ffffff",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>
        <TopBar />
        <main className="container">{children}</main>
        <BottomNav />
        <SwRegister />
      </body>
    </html>
  );
}
