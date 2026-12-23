import {
    createContext,
    useCallback,
    useContext,
    useEffect,
    useMemo,
    useState,
} from "react";
import {
    loginUser,
    logoutUser,
    normalizeApiError,
    refreshSession,
    registerAuthHandlers,
    registerUser,
    setAccessToken,
} from "../services/api";

const AuthContext = createContext(null);
const WORKSPACE_STORAGE_KEY = "nl2sql.active_workspace_id";

function clearClientSessionStorage() {
    try {
        localStorage.removeItem(WORKSPACE_STORAGE_KEY);
    } catch {
        // ignore storage restrictions
    }
}

export function AuthProvider({ children }) {
    const [user, setUser] = useState(null);
    const [authLoading, setAuthLoading] = useState(true);
    const [authNotice, setAuthNotice] = useState(null);

    const clearAuthState = useCallback((notice = null) => {
        setAccessToken(null);
        setUser(null);
        clearClientSessionStorage();
        setAuthNotice(notice);
    }, []);

    useEffect(() => {
        registerAuthHandlers({
            onAuthUpdated: (data) => {
                if (data?.user) {
                    setUser(data.user);
                }
            },
            onAuthExpired: () => {
                clearAuthState("Your session expired. Please sign in again.");
            },
        });
        return () => registerAuthHandlers({});
    }, [clearAuthState]);

    useEffect(() => {
        let active = true;
        const restore = async () => {
            try {
                const data = await refreshSession();
                if (!active) return;
                if (data?.access_token && data?.user) {
                    setAccessToken(data.access_token);
                    setUser(data.user);
                    setAuthNotice(null);
                } else {
                    clearAuthState(null);
                }
            } catch {
                if (!active) return;
                setAccessToken(null);
                setUser(null);
            } finally {
                if (active) setAuthLoading(false);
            }
        };
        restore();
        return () => {
            active = false;
        };
    }, [clearAuthState]);

    const login = useCallback(async (email, password) => {
        setAuthNotice(null);
        clearClientSessionStorage();
        const data = await loginUser({ email, password });
        setAccessToken(data.access_token);
        setUser(data.user);
        return data.user;
    }, []);

    const register = useCallback(async ({ email, password, displayName }) => {
        setAuthNotice(null);
        clearClientSessionStorage();
        const data = await registerUser({ email, password, displayName });
        setAccessToken(data.access_token);
        setUser(data.user);
        return data.user;
    }, []);

    const logout = useCallback(async () => {
        try {
            await logoutUser();
        } catch (err) {
            // Proceed with local cleanup even if network fails
            normalizeApiError(err);
        } finally {
            clearAuthState(null);
        }
    }, [clearAuthState]);

    const value = useMemo(
        () => ({
            user,
            isAuthenticated: Boolean(user),
            isAdmin: user?.global_role === "admin",
            authLoading,
            authNotice,
            clearNotice: () => setAuthNotice(null),
            login,
            register,
            logout,
        }),
        [user, authLoading, authNotice, login, register, logout]
    );

    return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

// eslint-disable-next-line react-refresh/only-export-components
export function useAuth() {
    const ctx = useContext(AuthContext);
    if (!ctx) {
        throw new Error("useAuth must be used inside AuthProvider");
    }
    return ctx;
}
