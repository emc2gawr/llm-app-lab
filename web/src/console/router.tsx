import { useEffect, useSyncExternalStore } from "react"

import { DEFAULT_ROUTE, NAV_ITEMS, type ConsoleRoute } from "@/features/console/routes"

/**
 * 控制台的 hash 路由。七个平级页面，需求只有三条：读 hash、切一页、刷新别 404。
 *
 * 为什么手写而不是引 react-router：hash 路由不需要服务端回退（后端也只挂了一个
 * `/console/` 入口），react-router 会换来一个运行时依赖、一层 Router/Route 的嵌套，
 * 以及和 `base: "./"` 的额外适配。P0 阶段不值得（G2：新依赖要逐项豁免）。
 *
 * 认三种写法：`#/logs`、`#logs`、`#/logs?tab=x`；`#` 与空串落到默认页。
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

  // 空 hash / 未知 hash 落回默认页时**改写地址**：不改写的话用户看到「页面对了、
  // 地址是错的」，刷新一次还是错地址。用 `replace` 而不是直接赋值：这一跳不是用户
  // 的导航动作，不该在后退栈里留一步。
  useEffect(() => {
    if (window.location.hash !== `#/${route}`) {
      window.location.replace(`#/${route}`)
    }
  }, [route])

  return route
}
