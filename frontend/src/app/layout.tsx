import type { Metadata } from "next";
import { Archivo } from "next/font/google";
import { Rail } from "@/components/Rail";
import { LiveProvider } from "@/lib/live";
import "./globals.css";

const archivo = Archivo({ subsets: ["latin"], axes: ["wdth"], variable: "--font-archivo", display: "swap" });

export const metadata: Metadata = {
  title: "Tour de contrôle supply chain",
  description: "Suivi en temps réel des cargaisons, prédiction des retards et équipe d'agents de résolution.",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="fr" className={archivo.variable}>
      <body className="min-h-dvh antialiased">
        <LiveProvider>
          <div className="flex min-h-dvh flex-col md:flex-row">
            <Rail />
            <main className="min-w-0 flex-1">{children}</main>
          </div>
        </LiveProvider>
      </body>
    </html>
  );
}
