export type Role = "agent" | "supervisor";

export function roles(value: unknown): Role[] {
  return Array.isArray(value)
    ? value.filter((item): item is Role => item === "agent" || item === "supervisor")
    : [];
}

export function allowed(method: string, path: string, membership: Role[]): boolean {
  const participates = membership.includes("agent") || membership.includes("supervisor");
  if (!participates) return false;
  const item = /^\/tickets\/[1-9]\d*$/;
  if (method === "GET") {
    return path === "/tickets" || item.test(path) || /^\/tickets\/[1-9]\d*\/history$/.test(path);
  }
  if (method === "POST") return path === "/tickets";
  return method === "PATCH" && item.test(path) && membership.includes("supervisor");
}