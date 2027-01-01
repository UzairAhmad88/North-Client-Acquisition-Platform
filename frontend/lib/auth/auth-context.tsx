"use client";

import React, { createContext, useContext, useEffect, useState } from "react";
import { api } from "@/lib/api/client";
import { demoActive, installDemoFetch, DEMO_USER } from "@/lib/demo/localDemo";
import { LocalDemoBanner } from "@/components/demo/LocalDemoBanner";

// Development builds only; see lib/demo/localDemo.ts. Installed before any page asks for data.
if (process.env.NODE_ENV === "development" && typeof window !== "undefined") {
  installDemoFetch(window);
}

export interface User {
  id: string;
  email: string;
  full_name: string;
  is_active: boolean;
  is_verified: boolean;
  role: string;
  created_at: string;
  last_login_at?: string;
}

interface AuthContextType {
  user: User | null;
  token: string | null;
  isLoading: boolean;
  login: (email: string, password: string) => Promise<void>;
  logout: () => void;
}

const AuthContext = createContext<AuthContextType | undefined>(undefined);

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [user, setUser] = useState<User | null>(null);
  const [token, setToken] = useState<string | null>(null);
  const [isLoading, setIsLoading] = useState<boolean>(true);

  useEffect(() => {
    const savedToken = localStorage.getItem("uzaii_token");
    if (savedToken) {
      setToken(savedToken);
      api<{ data: User }>("/auth/me")
        .then((res) => setUser(res.data))
        .catch(() => {
          localStorage.removeItem("uzaii_token");
          setToken(null);
          setUser(null);
        })
        .finally(() => setIsLoading(false));
    } else {
      if (process.env.NODE_ENV === "development" && demoActive(window)) {
        setUser(DEMO_USER);
      }
      setIsLoading(false);
    }
  }, []);

  const login = async (email: string, password: string) => {
    setIsLoading(true);
    try {
      const res = await api<{ data: { user: User; token: { access_token: string } } }>("/auth/login", {
        method: "POST",
        body: JSON.stringify({ email, password }),
      });
      const newToken = res.data.token.access_token;
      localStorage.setItem("uzaii_token", newToken);
      setToken(newToken);
      setUser(res.data.user);
    } catch (err) {
      localStorage.removeItem("uzaii_token");
      setToken(null);
      setUser(null);
      throw err;
    } finally {
      setIsLoading(false);
    }
  };

  const logout = () => {
    api("/auth/logout", { method: "POST" }).catch(() => {});
    localStorage.removeItem("uzaii_token");
    setToken(null);
    setUser(null);
  };

  return (
    <AuthContext.Provider value={{ user, token, isLoading, login, logout }}>
      {/* Before the page, so that it is listening when the page asks for data. */}
      {process.env.NODE_ENV === "development" && user?.id === DEMO_USER.id && <LocalDemoBanner />}
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth() {
  const context = useContext(AuthContext);
  if (!context) {
    throw new Error("useAuth must be used within an AuthProvider");
  }
  return context;
}
