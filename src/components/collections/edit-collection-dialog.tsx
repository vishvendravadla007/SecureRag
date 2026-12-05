"use client";

import * as React from "react";
import { useForm } from "react-hook-form";
import { zodResolver } from "@hookform/resolvers/zod";
import { z } from "zod";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { useUpdateCollection } from "@/lib/queries";
import type { Collection } from "@/lib/types";

const schema = z.object({
  name: z.string().min(2, "Give the collection a name"),
  description: z.string().max(240, "Keep the description under 240 characters"),
  visibility: z.enum(["everyone", "members", "restricted"]),
});

type FormValues = z.infer<typeof schema>;

interface EditCollectionDialogProps {
  collection: Collection | null;
  onOpenChange: (open: boolean) => void;
}

export function EditCollectionDialog({ collection, onOpenChange }: EditCollectionDialogProps) {
  const mutation = useUpdateCollection();

  const form = useForm<FormValues>({
    resolver: zodResolver(schema),
    values: collection
      ? {
          name: collection.name,
          description: collection.description,
          visibility: collection.visibility,
        }
      : undefined,
    defaultValues: { name: "", description: "", visibility: "members" },
  });

  const { handleSubmit, register, formState, setValue, watch } = form;
  const visibility = watch("visibility");

  const onSubmit = (values: FormValues) => {
    if (!collection) return;
    mutation.mutate(
      { id: collection.id, patch: values },
      {
        onSuccess: () => onOpenChange(false),
      },
    );
  };

  return (
    <Dialog open={Boolean(collection)} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-lg">
        <DialogHeader>
          <DialogTitle>Edit collection</DialogTitle>
          <DialogDescription>
            Rename this collection or update its description and visibility.
          </DialogDescription>
        </DialogHeader>

        <form onSubmit={handleSubmit(onSubmit)} className="space-y-4">
          <div className="space-y-2">
            <Label htmlFor="edit-collection-name">Name</Label>
            <Input id="edit-collection-name" {...register("name")} />
            {formState.errors.name ? (
              <p className="text-xs font-medium text-destructive" role="alert">
                {formState.errors.name.message}
              </p>
            ) : null}
          </div>

          <div className="space-y-2">
            <Label htmlFor="edit-collection-description">Description</Label>
            <Textarea id="edit-collection-description" rows={3} {...register("description")} />
            {formState.errors.description ? (
              <p className="text-xs font-medium text-destructive" role="alert">
                {formState.errors.description.message}
              </p>
            ) : null}
          </div>

          <div className="space-y-2">
            <Label>Visibility</Label>
            <Select
              value={visibility}
              onValueChange={(value) =>
                setValue("visibility", value as FormValues["visibility"], { shouldValidate: true })
              }
            >
              <SelectTrigger aria-label="Collection visibility">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="everyone">Everyone in the organization</SelectItem>
                <SelectItem value="members">Only assigned members</SelectItem>
                <SelectItem value="restricted">Restricted — owner approval required</SelectItem>
              </SelectContent>
            </Select>
          </div>

          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
              Cancel
            </Button>
            <Button type="submit" disabled={mutation.isPending}>
              {mutation.isPending ? "Saving…" : "Save changes"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
