import { describe, expect, it } from "vitest";
import { generalSettingsSchema } from "@/lib/validators/settings-general";

/**
 * Regression guard for the QA-found General-settings blocker:
 * the organization schema must accept the backend's neutral values for orgs
 * that have not configured a support email / default collection yet, otherwise
 * unrelated edits cannot be saved (empty strings and null must not fail).
 */
describe("generalSettingsSchema", () => {
  it("accepts an unset default collection (backend default: null)", () => {
    expect(
      generalSettingsSchema.safeParse({ organizationName: "QA Local Org", description: "", defaultCollectionId: null, supportEmail: "" }).success,
    ).toBe(true);
  });

  it("accepts empty description, empty support email, and unset default collection", () => {
    expect(
      generalSettingsSchema.safeParse({ organizationName: "QA Local Org", description: "", defaultCollectionId: null, supportEmail: "" }).success,
    ).toBe(true);
  });

  it("accepts a filled, well-formed support email", () => {
    expect(
      generalSettingsSchema.safeParse({ organizationName: "QA Local Org", description: "desc", defaultCollectionId: null, supportEmail: "ops@acme.com" }).success,
    ).toBe(true);
  });

  it("rejects a malformed support email", () => {
    const parsed = generalSettingsSchema.safeParse({ organizationName: "QA Local Org", description: "", defaultCollectionId: null, supportEmail: "not-an-email" });
    expect(parsed.success).toBe(false);
  });
});
