import { PrismaAdapter } from "@auth/prisma-adapter";
import bcrypt from "bcryptjs";
import NextAuth from "next-auth";
import Credentials from "next-auth/providers/credentials";
import GitHub from "next-auth/providers/github";
import Google from "next-auth/providers/google";

import { authCookies } from "@/lib/auth-cookies";
import { prisma } from "@/lib/prisma";
import { findUserByEmail } from "@/lib/users";

export const { handlers, signIn, signOut, auth } = NextAuth({
  adapter: PrismaAdapter(prisma),
  session: { strategy: "jwt" },
  // The site only listens on this computer (see scripts/dev.mjs). Without
  // this, login fails as soon as it is run with `next start`.
  trustHost: true,
  cookies: authCookies,
  pages: {
    signIn: "/signin",
  },
  providers: [
    // Only offered when they are set up (see the sign-in page).
    ...(process.env.AUTH_GOOGLE_ID
      ? [Google({ clientId: process.env.AUTH_GOOGLE_ID, clientSecret: process.env.AUTH_GOOGLE_SECRET })]
      : []),
    ...(process.env.AUTH_GITHUB_ID
      ? [GitHub({ clientId: process.env.AUTH_GITHUB_ID, clientSecret: process.env.AUTH_GITHUB_SECRET })]
      : []),
    Credentials({
      name: "Email and Password",
      credentials: {
        email: { label: "Email", type: "email" },
        password: { label: "Password", type: "password" },
      },
      authorize: async (credentials) => {
        const password = credentials?.password;
        if (typeof password !== "string" || !password) return null;

        const user = await findUserByEmail(credentials?.email);
        if (!user?.passwordHash) return null;

        const valid = await bcrypt.compare(password, user.passwordHash);
        if (!valid) return null;

        return { id: user.id, email: user.email, name: user.name, image: user.image };
      },
    }),
  ],
  callbacks: {
    async jwt({ token, user }) {
      if (user) {
        token.id = user.id;
      }
      return token;
    },
    async session({ session, token }) {
      // `token.sub` is always populated by NextAuth from the user id on
      // initial sign-in (it's a standard JWT claim, set before our own `jwt`
      // callback even runs), so it's a safe fallback for older session
      // cookies issued before `token.id` was added above — without this,
      // any session minted before that change stays permanently missing
      // `user.id` (since JWT-strategy sessions are never re-synced with the
      // DB), which silently breaks every backend-authenticated request.
      const id = (token.id as string | undefined) ?? token.sub;
      if (session.user && id) {
        session.user.id = id;
      }
      return session;
    },
  },
});
