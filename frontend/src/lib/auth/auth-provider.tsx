"use client";

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from "react";
import {
  getCurrentUser,
  login as requestLogin,
  logout as requestLogout,
  type AuthUser,
} from "@/lib/api/auth";
import { accessTokenStore } from "@/lib/api/client";

interface AuthContextValue {
  user: AuthUser | null;
  isLoading: boolean;
  login: (username: string, password: string) => Promise<void>;
  logout: () => Promise<void>;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<AuthUser | null>(null);
  const [isLoading, setIsLoading] = useState(
    () => accessTokenStore.get() !== null,
  );

  useEffect(() => {
    let active = true;
    const token = accessTokenStore.get();
    if (!token) return;

    void getCurrentUser()
      .then((currentUser) => {
        if (active && accessTokenStore.get() === token) {
          setUser(currentUser);
        }
      })
      .catch(() => {
        if (active && accessTokenStore.get() === token) {
          accessTokenStore.clear();
          setUser(null);
        }
      })
      .finally(() => {
        if (active) setIsLoading(false);
      });

    return () => {
      active = false;
    };
  }, []);

  const login = useCallback(async (username: string, password: string) => {
    setIsLoading(true);
    try {
      const issued = await requestLogin(username, password);
      accessTokenStore.set(issued.access_token);
      setUser(await getCurrentUser());
    } catch (error) {
      accessTokenStore.clear();
      setUser(null);
      throw error;
    } finally {
      setIsLoading(false);
    }
  }, []);

  const logout = useCallback(async () => {
    try {
      if (accessTokenStore.get()) await requestLogout();
    } finally {
      accessTokenStore.clear();
      setUser(null);
    }
  }, []);

  const value = useMemo(
    () => ({ user, isLoading, login, logout }),
    [user, isLoading, login, logout],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const context = useContext(AuthContext);
  if (!context) {
    throw new Error("useAuth must be used inside AuthProvider");
  }
  return context;
}
