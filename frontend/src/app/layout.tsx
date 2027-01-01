import "./globals.css";
import type { Metadata, Viewport } from "next";

export const metadata: Metadata = {
  title: "ReconGrid • Settlement Reconciliation Console",
  description:
    "Deterministic settlement reconciliation, fee decomposition (MDR 2% + GST 18%), Section 194-O TDS deduction, multi-candidate conflict resolution, and audited ledger verification for Razorpay merchants.",
  keywords: [
    "Reconciliation",
    "Razorpay",
    "Fintech",
    "Bank Statement",
    "MDR Fee",
    "GST ITC",
    "Section 194-O",
    "Settlement Diagnostics",
    "Audit Trail",
  ],
};

export const viewport: Viewport = {
  themeColor: "#090a0f",
  width: "device-width",
  initialScale: 1,
};

export default function RootLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  const themeScript = `(function(){try{var t=localStorage.getItem("recongrid-theme");if(t==="light"||t==="dark"){document.documentElement.setAttribute("data-theme",t);}}catch(e){}})();`;

  return (
    <html lang="en" className="scroll-smooth" suppressHydrationWarning>
      <head>
        <script dangerouslySetInnerHTML={{ __html: themeScript }} />
      </head>
      <body className="bg-[var(--background)] text-[var(--foreground)] min-h-screen antialiased selection:bg-neutral-800 selection:text-white font-sans">
        {children}
      </body>
    </html>
  );
}
