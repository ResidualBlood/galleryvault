export { galleryThumbUrl } from "@/api/library";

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
