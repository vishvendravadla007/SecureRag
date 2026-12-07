"use client";

import * as React from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useForm } from "react-hook-form";
import { zodResolver } from "@hookform/resolvers/zod";
import { z } from "zod";
import { Loader2, UserCheck } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { PasswordInput } from "@/components/auth/password-input";
import { PasswordStrength } from "@/components/auth/password-strength";
import { acceptInvite } from "@/lib/api/auth";
import { useAuthStore, useUIStore } from "@/stores/ui";

const schema = z
  .object({
    name: z.string().trim().min(2, "Enter your full name").max(120),
    password: z.string().min(8, "Password must be at least 8 characters"),
    confirmPassword: z.string().min(8, "Confirm your password"),
  })
  .refine((values) => values.password === values.confirmPassword, {
    message: "Passwords do not match",
    path: ["confirmPassword"],
  });

type FormValues = z.infer<typeof schema>;

export default function AcceptInvitePage() {
  return (
    <React.Suspense
      fallback={
        <div className="flex min-h-[40vh] items-center justify-center">
          <Loader2 className="h-6 w-6 animate-spin text-muted-foreground" />
        </div>
      }
    >
      <AcceptInviteContent />
    </React.Suspense>
  );
}

function AcceptInviteContent() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const token = searchParams.get("token") ?? "";
  const authLogin = useAuthStore((state) => state.login);
  const setActiveOrganization = useUIStore((state) => state.setActiveOrganization);
  const [error, setError] = React.useState<string | null>(null);

  const form = useForm<FormValues>({
    resolver: zodResolver(schema),
    defaultValues: { name: "", password: "", confirmPassword: "" },
  });

  const { handleSubmit, register, formState, watch } = form;
  const submitting = formState.isSubmitting;
  const password = watch("password");

  const onSubmit = async (values: FormValues) => {
    setError(null);
    if (!token) {
      setError("This invitation link is missing or invalid.");
      return;
    }
    try {
      const session = await acceptInvite({
        token,
        password: values.password,
        name: values.name,
      });
      authLogin(session.user, session.organizations);
      setActiveOrganization(session.user.organizationId);
      router.replace("/app/dashboard");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unable to accept this invitation.");
    }
  };

  if (!token) {
    return (
      <div className="text-center">
        <h1 className="text-xl font-semibold tracking-tight">Invalid invitation link</h1>
        <p className="mt-2 text-sm text-muted-foreground">
          This workspace invitation link is missing or invalid. Ask your workspace admin to send a new invitation.
        </p>
        <Button asChild className="mt-6 w-full">
          <Link href="/login">Back to sign in</Link>
        </Button>
      </div>
    );
  }

  return (
    <div>
      <div className="mb-6">
        <span className="mb-4 flex h-11 w-11 items-center justify-center rounded-lg bg-primary/10 text-primary">
          <UserCheck className="h-5 w-5" />
        </span>
        <h1 className="text-xl font-semibold tracking-tight">Accept workspace invitation</h1>
        <p className="mt-1.5 text-sm text-muted-foreground">
          Set your name and password to activate your SecureRAG workspace access.
        </p>
      </div>

      {error ? (
        <p
          className="mb-4 rounded-md border border-destructive/30 bg-destructive/10 px-3 py-2 text-sm text-destructive"
          role="alert"
        >
          {error}
        </p>
      ) : null}

      <form onSubmit={handleSubmit(onSubmit)} className="space-y-4" noValidate>
        <div className="space-y-2">
          <Label htmlFor="name">Full name</Label>
          <Input
            id="name"
            type="text"
            autoComplete="name"
            placeholder="Alex Morgan"
            aria-invalid={Boolean(formState.errors.name)}
            {...register("name")}
          />
          {formState.errors.name ? (
            <p className="text-xs font-medium text-destructive" role="alert">
              {formState.errors.name.message}
            </p>
          ) : null}
        </div>

        <div className="space-y-2">
          <Label htmlFor="password">Password</Label>
          <PasswordInput
            id="password"
            autoComplete="new-password"
            placeholder="••••••••••••"
            aria-invalid={Boolean(formState.errors.password)}
            {...register("password")}
          />
          <PasswordStrength password={password} />
          {formState.errors.password ? (
            <p className="text-xs font-medium text-destructive" role="alert">
              {formState.errors.password.message}
            </p>
          ) : null}
        </div>

        <div className="space-y-2">
          <Label htmlFor="confirmPassword">Confirm password</Label>
          <PasswordInput
            id="confirmPassword"
            autoComplete="new-password"
            placeholder="••••••••••••"
            aria-invalid={Boolean(formState.errors.confirmPassword)}
            {...register("confirmPassword")}
          />
          {formState.errors.confirmPassword ? (
            <p className="text-xs font-medium text-destructive" role="alert">
              {formState.errors.confirmPassword.message}
            </p>
          ) : null}
        </div>

        <Button type="submit" className="w-full" disabled={submitting}>
          {submitting ? (
            <>
              <Loader2 className="mr-2 h-4 w-4 animate-spin" />
              Activating workspace…
            </>
          ) : (
            "Join workspace"
          )}
        </Button>
      </form>

      <p className="mt-6 text-center text-sm">
        Already have an account?{" "}
        <Link href="/login" className="font-medium text-primary hover:underline">
          Sign in
        </Link>
      </p>
    </div>
  );
}
