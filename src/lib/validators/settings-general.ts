import { z } from "zod";

/**
 * General organization settings schema (frontend contract mirror).
 *
 * Regression note (QA 2026-11): the backend treats `default_collection_id` as
 * nullable (default NULL) and an unset support email as an empty string, so the
 * frontend schema must accept both — an unset default collection must not block
 * saving unrelated org edits, and an empty support email is valid.
 */
export const generalSettingsSchema = z.object({
  organizationName: z.string().min(2, "Organization name is required"),
  description: z.string().max(280, "Keep the description under 280 characters"),
  defaultCollectionId: z.union([z.string().min(1, "Pick a default collection"), z.literal(""), z.null()]),
  supportEmail: z.union([z.literal(""), z.email("Enter a valid email address")]),
});
