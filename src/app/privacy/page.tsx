import Link from "next/link";
import { ArrowLeft, ShieldCheck } from "lucide-react";

export const metadata = {
  title: "Privacy Policy — SecureRAG",
};

export default function PrivacyPage() {
  return (
    <main className="min-h-screen bg-background px-4 py-12">
      <div className="mx-auto max-w-2xl space-y-6 rounded-2xl border bg-card p-6 sm:p-8">
        <div className="flex items-center justify-between gap-4 border-b pb-4">
          <div className="flex items-center gap-2.5">
            <span className="flex h-8 w-8 items-center justify-center rounded-lg bg-primary text-primary-foreground">
              <ShieldCheck className="h-4 w-4" />
            </span>
            <h1 className="text-xl font-semibold tracking-tight">Privacy Policy</h1>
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
            SecureRAG enforces strict multi-tenant data isolation across PostgreSQL records, Qdrant
            vector indexes, and private object storage. Tenant identifiers are always derived from
            verified authentication credentials.
          </p>
          <p>
            API keys, passwords, and refresh tokens are hashed server-side and never surfaced in
            application logs or responses after creation. Audit logs capture administrative actions
            without storing sensitive credentials.
          </p>
          <p>
            You may remove documents, revoke API keys, or update security policies at any time from
            your workspace administration console.
          </p>
        </section>

        <div className="flex flex-wrap gap-4 border-t pt-4 text-xs text-muted-foreground">
          <Link href="/terms" className="font-medium text-primary hover:underline">
            Terms of Service
          </Link>
          <Link href="/login" className="font-medium text-primary hover:underline">
            Sign in
          </Link>
        </div>
      </div>
    </main>
  );
}
