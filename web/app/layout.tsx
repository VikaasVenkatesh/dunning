import type { Metadata } from "next";
import "./globals.css";
import Nav from "./nav";

export const metadata: Metadata = {
  title: "Dunning review",
  description: "Collections agent review queue (synthetic demo data)",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>
        <header className="top">
          <span className="brand">Dunning</span>
          <Nav />
          <span className="demo">Synthetic demo data. Fictional companies. No email is ever sent.</span>
        </header>
        <main>{children}</main>
      </body>
    </html>
  );
}
