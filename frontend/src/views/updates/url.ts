import { galleryThumbEp } from "@/api/galleries";

export function safeHref(value: unknown): string {
  const text = String(value ?? "").trim();
  if (text.includes("\\")) return "#";
  return /^(https?:\/\/|#|\/(?!\/))/i.test(text) ? text : "#";
}

export function coverSrc(value: unknown): string {
  const text = String(value ?? "").trim();
  if (text.includes("\\")) return "";
  return /^(data:image\/(png|jpeg|gif|webp);base64,|https?:\/\/|\/(?!\/))/i.test(text)
    ? text
    : "";
}

export function galleryThumbUrl(galleryId: number, page = 0): string {
  return galleryThumbEp.path
    .replace("{id}", String(galleryId))
    .replace("{id}", String(page));
}
