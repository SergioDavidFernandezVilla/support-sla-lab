import { describe, expect, it } from "vitest";
import { allowed, roles } from "./policy.js";

describe("support roles", () => {
  it("uses explicit realm roles", () => {
    expect(roles(["default-roles", "agent", "admin"])).toEqual(["agent"]);
    expect(roles("supervisor")).toEqual([]);
  });
  it("lets agents read and create but not edit", () => {
    expect(allowed("GET", "/tickets/42/history", ["agent"])).toBe(true);
    expect(allowed("POST", "/tickets", ["agent"])).toBe(true);
    expect(allowed("PATCH", "/tickets/42", ["agent"])).toBe(false);
  });
  it("lets supervisors edit existing tickets only", () => {
    expect(allowed("PATCH", "/tickets/42", ["supervisor"])).toBe(true);
    expect(allowed("PATCH", "/tickets/42/history", ["supervisor"])).toBe(false);
    expect(allowed("DELETE", "/tickets/42", ["supervisor"])).toBe(false);
  });
  it("fails closed for anonymous users and unknown API paths", () => {
    expect(allowed("GET", "/tickets", [])).toBe(false);
    expect(allowed("GET", "/health", ["supervisor"])).toBe(false);
    expect(allowed("GET", "/tickets/42/extra", ["supervisor"])).toBe(false);
  });
});