import Link from "next/link";
import { ArrowLeft, BookOpen } from "lucide-react";

export const metadata = {
  title: "Terms of Service — SecureRAG",
};

export default function TermsPage() {
  return (
    <main className="min-h-screen bg-background px-4 py-12">
      <div className="mx-auto max-w-2xl space-y-6 rounded-2xl border bg-card p-6 sm:p-8">
        <div className="flex items-center justify-between gap-4 border-b pb-4">
          <div className="flex items-center gap-2.5">
            <span className="flex h-8 w-8 items-center justify-center rounded-lg bg-primary text-primary-foreground">
              <BookOpen className="h-4 w-4" />
            </span>
            <h1 className="text-xl font-semibold tracking-tight">Terms of Service</h1>
          </div>
          <Link
            href="/signup"
            className="inline-flex items-center gap-1.5 text-sm font-medium text-primary hover:underline"
          >
            <ArrowLeft className="h-4 w-4" /> Back to sign up
          </Link>
        </div>

        <section className="space-y-4 text-sm leading-relaxed text-muted-foreground">
          <p>
            By creating a SecureRAG workspace, you agree to process only authorized organizational
            documents and uphold role-based access controls assigned to your tenant.
          </p>
          <p>
            All uploaded files, vector embeddings, and conversation records remain scoped strictly
            to your organization&apos;s tenant boundary. Administrators are responsible for managing
            user invitations, API keys, and retention policies.
          </p>
          <p>
            Automated retrieval outputs include verifiable source citations; users must review
            cited source passages before relying on generated summaries for compliance or legal
            decisions.
          </p>
        </section>

        <div className="flex flex-wrap gap-4 border-t pt-4 text-xs text-muted-foreground">
          <Link href="/privacy" className="font-medium text-primary hover:underline">
            Privacy Policy
          </Link>
          <Link href="/login" className="font-medium text-primary hover:underline">
            Sign in
          </Link>
        </div>
      </div>
    </main>
  );
}
