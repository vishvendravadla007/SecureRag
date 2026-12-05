"use client";

import * as React from "react";
import { toast } from "sonner";
import { KeyRound, ShieldCheck, UserCog } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Badge } from "@/components/ui/badge";
import { SettingsSection } from "@/components/settings/settings-section";
import { PasswordInput } from "@/components/auth/password-input";
import { changePassword, updateProfile } from "@/lib/api/auth";
import { useAuthStore } from "@/stores/ui";

export default function ProfileSettingsPage() {
  const user = useAuthStore((state) => state.user);
  const authLogin = useAuthStore((state) => state.login);
  const updateUser = useAuthStore((state) => state.updateUser);

  const [name, setName] = React.useState(user?.name ?? "");
  const [department, setDepartment] = React.useState(user?.department ?? "General");
  const [savingProfile, setSavingProfile] = React.useState(false);

  const [currentPassword, setCurrentPassword] = React.useState("");
  const [newPassword, setNewPassword] = React.useState("");
  const [confirmPassword, setConfirmPassword] = React.useState("");
  const [savingPassword, setSavingPassword] = React.useState(false);

  React.useEffect(() => {
    if (user) {
      setName(user.name);
      setDepartment(user.department || "General");
    }
  }, [user]);

  const profileDirty = Boolean(
    user && (name.trim() !== user.name || department.trim() !== (user.department || "General")),
  );

  const saveProfile = async () => {
    if (!name.trim()) {
      toast.error("Name cannot be empty.");
      return;
    }
    setSavingProfile(true);
    try {
      const session = await updateProfile({
        name: name.trim(),
        department: department.trim() || "General",
      });
      authLogin(session.user, session.organizations);
      updateUser({ name: session.user.name, department: session.user.department });
      toast.success("Profile updated.");
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "Failed to update profile.");
    } finally {
      setSavingProfile(false);
    }
  };

  const handlePasswordSubmit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!currentPassword) {
      toast.error("Enter your current password.");
      return;
    }
    if (newPassword.length < 8) {
      toast.error("New password must be at least 8 characters.");
      return;
    }
    if (newPassword !== confirmPassword) {
      toast.error("New passwords do not match.");
      return;
    }
    setSavingPassword(true);
    try {
      await changePassword({ currentPassword, newPassword });
      setCurrentPassword("");
      setNewPassword("");
      setConfirmPassword("");
      toast.success("Password updated successfully.");
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "Could not change password.");
    } finally {
      setSavingPassword(false);
    }
  };

  return (
    <div className="space-y-6">
      <SettingsSection
        id="account-profile"
        title="Your profile"
        description="Personal details displayed across activity logs, documents, and team lists."
        dirty={profileDirty}
        saving={savingProfile}
        onSave={() => void saveProfile()}
      >
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border bg-muted/20 p-3.5">
          <div className="flex items-center gap-3">
            <span className="flex h-10 w-10 items-center justify-center rounded-full bg-primary/10 text-primary">
              <UserCog className="h-5 w-5" />
            </span>
            <div>
              <p className="text-sm font-medium">{user?.email ?? "—"}</p>
              <p className="text-xs text-muted-foreground">Signed-in workspace account</p>
            </div>
          </div>
          <Badge variant="outline" className="gap-1.5 capitalize">
            <ShieldCheck className="h-3.5 w-3.5 text-success" />
            {user?.role ?? "member"}
          </Badge>
        </div>

        <div className="grid gap-4 sm:grid-cols-2">
          <div className="space-y-2">
            <Label htmlFor="profile-name">Full name</Label>
            <Input
              id="profile-name"
              value={name}
              onChange={(event) => setName(event.target.value)}
              placeholder="Your name"
            />
          </div>
          <div className="space-y-2">
            <Label htmlFor="profile-department">Department</Label>
            <Input
              id="profile-department"
              value={department}
              onChange={(event) => setDepartment(event.target.value)}
              placeholder="Engineering, Security, HR…"
            />
          </div>
        </div>
      </SettingsSection>

      <SettingsSection
        id="account-password"
        title="Change password"
        description="Update your sign-in password. Uses Argon2id hashing on the server."
      >
        <form onSubmit={(event) => void handlePasswordSubmit(event)} className="space-y-4">
          <div className="space-y-2">
            <Label htmlFor="current-password">Current password</Label>
            <PasswordInput
              id="current-password"
              autoComplete="current-password"
              value={currentPassword}
              onChange={(event) => setCurrentPassword(event.target.value)}
            />
          </div>
          <div className="grid gap-4 sm:grid-cols-2">
            <div className="space-y-2">
              <Label htmlFor="new-password">New password</Label>
              <PasswordInput
                id="new-password"
                autoComplete="new-password"
                value={newPassword}
                onChange={(event) => setNewPassword(event.target.value)}
                placeholder="At least 8 characters"
              />
            </div>
            <div className="space-y-2">
              <Label htmlFor="confirm-new-password">Confirm new password</Label>
              <PasswordInput
                id="confirm-new-password"
                autoComplete="new-password"
                value={confirmPassword}
                onChange={(event) => setConfirmPassword(event.target.value)}
              />
            </div>
          </div>
          <div className="flex justify-end">
            <Button type="submit" disabled={savingPassword}>
              <KeyRound className="mr-2 h-4 w-4" />
              {savingPassword ? "Updating…" : "Update password"}
            </Button>
          </div>
        </form>
      </SettingsSection>
    </div>
  );
}
