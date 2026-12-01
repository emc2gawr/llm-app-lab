import { useEffect, useSyncExternalStore } from "react"

import { DEFAULT_ROUTE, NAV_ITEMS, type ConsoleRoute } from "@/features/console/routes"

/**
 * 控制台 hash 路由：认 `#/logs`、`#logs`、`#/logs?tab=x`，`#` 与空串落到默认页。
 */
function parse(rawHash: string): ConsoleRoute {
  const name = rawHash.replace(/^#\/?/, "").split("?")[0]
  const hit = NAV_ITEMS.find((item) => item.id === name)
  return hit === undefined ? DEFAULT_ROUTE : hit.id
}

function subscribe(onChange: () => void): () => void {
  window.addEventListener("hashchange", onChange)
  return () => {
    window.removeEventListener("hashchange", onChange)
  }
}

function getSnapshot(): ConsoleRoute {
  return parse(window.location.hash)
}

/** 写地址栏。hash 没变时浏览器不触发 `hashchange`，所以重复点当前页是空操作。 */
export function navigate(route: ConsoleRoute): void {
  window.location.hash = `#/${route}`
}

export function useHashRoute(): ConsoleRoute {
  const route = useSyncExternalStore(subscribe, getSnapshot, () => DEFAULT_ROUTE)

  // 空 hash / 未知 hash 落回默认页时改写地址：不改写则页面与地址不一致，刷新还是错地址；
  // 用 `replace` 而非赋值：这一跳不是用户导航，不该在后退栈里留一步。
  useEffect(() => {
    if (window.location.hash !== `#/${route}`) {
      window.location.replace(`#/${route}`)
    }
  }, [route])

  return route
}
