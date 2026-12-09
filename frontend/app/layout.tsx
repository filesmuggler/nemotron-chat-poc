import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "StudyLab — Don't just read it. Learn it.",
  description: "Upload a PDF, then learn it with a grounded tutor: explanations, Socratic questions and oral exams.",
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
