import { create } from 'zustand'
import { persist, createJSONStorage } from 'zustand/middleware'
import { isAxiosError } from 'axios'
import { toast } from 'sonner'
import i18n from '../i18n'
import { apiClient, publicClient, refreshSessionQuietly } from '../api/client'
import { resetSessionCache } from '../api/queryClient'

// One-time migration purge: builds before the cookie-auth switch (§6.5)
// stored access_token / refresh_token in localStorage. The current code never
// reads them, but a stale 30-day refresh_token left in localStorage on the
// shared infrasafe.uz origin is exactly the XSS-exposed credential §6.5/R-8
// set out to eliminate. Drop them on load.
localStorage.removeItem('access_token')
localStorage.removeItem('refresh_token')
// SEC-018: prior builds persisted UI identity (id/roles) under localStorage
// 'auth-store'. We now persist to sessionStorage (below); purge the stale
// localStorage copy so an XSS can't read roles/id after this deploy.
localStorage.removeItem('auth-store')

// Web SPA auth: tokens live only in httpOnly cookies (uk_access on Path=/uk/,
// uk_refresh on Path=/uk/api/). The store holds user identity for UI gating.
// TWA flow uses its own store/client (Bearer-based) — do not mix the two.
interface AuthUser {
  id: number
  roles: string[]
  /** RBAC: действия из профиля — по ним гейтятся разделы и кнопки (docs/tech/RBAC.md). */
  actions?: string[]
  first_name?: string
  has_password?: boolean
}

interface AuthState {
  user: AuthUser | null
  isAuthenticated: boolean
  // True until the cold-start cookie probe (bootstrap) resolves. Route guards
  // render a spinner while hydrating instead of bouncing to /login, so a fresh
  // tab with a valid (shared) httpOnly cookie isn't wrongly treated as logged out.
  hydrating: boolean
  bootstrap: () => Promise<void>
  login: (access_token?: string) => Promise<void>
  /** false — сервер не завершил сессию: cookie живы, пользователь остаётся в системе. */
  logout: () => Promise<boolean>
}

type SetUser = (patch: Partial<AuthState>) => void

let bootstrapInFlight: Promise<void> | null = null
let revalidateInFlight: Promise<void> | null = null

/**
 * Тихо обновить роли/права вкладки, восстановленной из sessionStorage.
 *
 * Без этого вкладка, открытая до выкатки нового действия RBAC (или до смены
 * прав в «Роли и права»), жила со старым списком `actions` до закрытия — F5
 * не помогал (sessionStorage переживает перезагрузку), и кнопки по новым
 * правам были скрыты. Один GET без refresh-фолбэка и без редиректа: истёкшую
 * сессию разрулит обычный поток apiClient на следующем запросе, а второй
 * refresh-запрос здесь мог бы отозвать всю family как reuse (AUD7-CODE-01).
 */
function revalidateProfile(set: SetUser, get: () => AuthState): Promise<void> {
  if (!revalidateInFlight) {
    revalidateInFlight = publicClient.get('/api/v2/profile')
      .then(({ data }) => {
        // Пока шёл запрос, пользователь мог выйти — не воскрешать сессию.
        if (get().isAuthenticated) set({ user: data })
      })
      .catch(() => {})
      .finally(() => { revalidateInFlight = null })
  }
  return revalidateInFlight
}

async function probeSession(set: SetUser): Promise<void> {
  try {
    const { data } = await publicClient.get('/api/v2/profile')
    set({ user: data, isAuthenticated: true, hydrating: false })
  } catch {
    try {
      await refreshSessionQuietly()
      const { data } = await publicClient.get('/api/v2/profile')
      set({ user: data, isAuthenticated: true, hydrating: false })
    } catch {
      set({ hydrating: false }) // сессии нет — guard'ы отправят на /login сами
    }
  }
}

export const useAuthStore = create<AuthState>()(
  persist(
    (set, get) => ({
      user: null,
      isAuthenticated: false,
      hydrating: true,
      // Cold-start session recovery. The UI auth flag lives in sessionStorage
      // (SEC-018, per-tab), but the httpOnly cookies are shared across tabs — so a
      // new tab (e.g. an InfraSafe "Открыть в УК" deep-link opened via target=_blank)
      // starts with no flag yet a live session. Probe /profile with the cookie to
      // recover it. Uses publicClient (no 401-redirect interceptor) and a manual
      // refresh fallback so a merely-expired access cookie doesn't drop the session,
      // and a genuine no-session case fails quietly → guards redirect to /login.
      //
      // AUD7-CODE-01: refresh-fallback идёт через координатор client.ts
      // (refreshSessionQuietly — in-flight дедуп, Web Locks между вкладками,
      // маркер свежести), а повторный bootstrap (StrictMode, несколько guard'ов)
      // делит один in-flight промис — иначе один refresh-cookie уходил на сервер
      // дважды, и второй запрос отзывал всю family как reuse.
      bootstrap: () => {
        // Пользователь из sessionStorage без `actions` — вкладка открыта до
        // выкатки RBAC: без повторного запроса профиля гейты скрыли бы всё.
        if (get().isAuthenticated && get().user?.actions) {
          set({ hydrating: false })
          // Показываем сразу, права освежаем в фоне (новые действия после выкатки).
          void revalidateProfile(set, get)
          return Promise.resolve()
        }
        if (!bootstrapInFlight) {
          bootstrapInFlight = probeSession(set).finally(() => { bootstrapInFlight = null })
        }
        return bootstrapInFlight
      },
      login: async () => {
        // Cookies are already set by POST /api/v2/auth/login response;
        // fetch profile to materialise UI-facing identity.
        const { data } = await apiClient.get('/api/v2/profile')
        // A9-P2-29: остатки прошлой сессии (если выход был не через logout).
        resetSessionCache()
        set({ user: data, isAuthenticated: true, hydrating: false })
      },
      logout: async () => {
        // Server clears uk_access / uk_refresh cookies; no body needed.
        // Сбой нельзя показать как выход: cookie живы, и обновление страницы вернуло бы
        // сессию следующему за этим компьютером. 401 — сессии уже нет, это выход.
        try {
          await publicClient.post('/api/v2/auth/logout')
        } catch (error: unknown) {
          if (!isAxiosError(error) || error.response?.status !== 401) {
            toast.error(i18n.t('common.logoutFailed'))
            return false
          }
        }
        // A9-P2-29: set и clear идут синхронно подряд, до ближайшего рендера.
        // clear() не будит смонтированные observer'ы (удаление из кэша их не
        // рефетчит), а следующий рендер с isAuthenticated=false размонтирует
        // защищённые страницы раньше, чем они успели бы запросить данные снова.
        set({ user: null, isAuthenticated: false })
        resetSessionCache()
        return true
      },
    }),
    {
      name: 'auth-store',
      // SEC-018: identity lives in sessionStorage, not localStorage — survives a
      // reload within the tab (ProtectedRoute reads isAuthenticated synchronously,
      // so the cookie-backed session stays usable) but is cleared on tab close,
      // shrinking the XSS exposure window from 30 days to the tab lifetime.
      storage: createJSONStorage(() => sessionStorage),
      partialize: (state) => ({
        user: state.user
          ? {
            id: state.user.id,
            first_name: state.user.first_name,
            roles: state.user.roles,
            actions: state.user.actions,
          }
          : null,
        isAuthenticated: state.isAuthenticated,
      }),
    }
  )
)
