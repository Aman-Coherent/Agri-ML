import bcrypt from "bcryptjs";
import { NextResponse } from "next/server";

import { prisma } from "@/lib/prisma";
import { findUserByEmail, normalizeEmail } from "@/lib/users";

export async function POST(request: Request) {
  const body = await request.json().catch(() => null);
  const name = typeof body?.name === "string" ? body.name.trim().slice(0, 100) : "";
  const email = normalizeEmail(body?.email);
  const password = body?.password;

  // bcrypt only looks at the first 72 bytes of a password.
  if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email) || typeof password !== "string" || password.length < 8 || Buffer.byteLength(password) > 72) {
    return NextResponse.json(
      { error: "Please enter a valid e-mail address and a password of 8 to 72 characters." },
      { status: 400 }
    );
  }

  if (await findUserByEmail(email)) {
    return NextResponse.json(
      { error: "An account with this email already exists. Try signing in instead." },
      { status: 409 }
    );
  }

  const passwordHash = await bcrypt.hash(password, 12);
  const user = await prisma.user.create({
    data: { email, name: name || email.split("@")[0], passwordHash },
  });

  return NextResponse.json({ id: user.id, email: user.email });
}
