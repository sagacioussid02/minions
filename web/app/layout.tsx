import type { Metadata } from "next";
import { ClerkProvider } from "@clerk/nextjs";
import { Geist, Geist_Mono } from "next/font/google";
import "./globals.css";
import { Providers } from "./providers";
import { clerkKeysPresent } from "@/lib/clerk-config";
import { PreviewBanner } from "@/components/admin/PreviewBanner";

const geistSans = Geist({ variable: "--font-geist-sans", subsets: ["latin"] });
const geistMono = Geist_Mono({ variable: "--font-geist-mono", subsets: ["latin"] });

export const metadata: Metadata = {
  title: "minions HQ",
  description: "Operator console for the autonomous AI engineering org.",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  const hasClerk = clerkKeysPresent();
  const layout = (
    <html
      lang="en"
      className={`${geistSans.variable} ${geistMono.variable} h-full antialiased`}
    >
      <body className="min-h-full">
        {hasClerk ? (
          <>
            {/* Renders only while the operator previews a tenant (#287). */}
            <PreviewBanner />
            <Providers>{children}</Providers>
          </>
        ) : (
          children
        )}
      </body>
    </html>
  );
  // The static sample page needs neither a Clerk provider nor tenant data.
  // Middleware denies other app requests when keys are absent.
  if (!hasClerk) return layout;
  return (
    <ClerkProvider
      signInUrl="/sign-in"
      signUpUrl="/sign-up"
      afterSignOutUrl="/"
    >
      {layout}
    </ClerkProvider>
  );
}
