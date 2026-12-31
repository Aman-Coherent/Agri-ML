import { prisma } from "@/lib/prisma";

export function normalizeEmail(value: unknown): string {
  return typeof value === "string" ? value.trim().toLowerCase() : "";
}

/**
 * E-mail addresses are stored in lower case. Accounts made before December
 * 2026 may hold capitals, so those are still found.
 */
export async function findUserByEmail(value: unknown) {
  const email = normalizeEmail(value);
  if (!email) return null;
  const exact = await prisma.user.findUnique({ where: { email } });
  if (exact) return exact;
  const rows = await prisma.$queryRaw<{ id: string }[]>`SELECT id FROM "User" WHERE lower(email) = ${email} LIMIT 1`;
  return rows[0] ? prisma.user.findUnique({ where: { id: rows[0].id } }) : null;
}
