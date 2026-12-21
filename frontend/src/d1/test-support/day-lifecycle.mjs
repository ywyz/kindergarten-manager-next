/**
 * Real Vue component mounting for the day-plan tests.
 *
 * The editor and workbench SFC scripts register onMounted/onBeforeUnmount
 * hooks. Running their setup through Vue's real renderer, with a tiny in-memory
 * host tree, keeps lifecycle hooks, watches and reactive props in a real
 * component instance without a DOM or another dependency.
 */
import * as vue from 'vue'

function createHost() {
  const makeNode = (type, text) => ({
    type,
    text,
    props: {},
    children: [],
    parent: null,
  })
  const ops = {
    patchProp(el, key, _prev, next) {
      el.props[key] = next
    },
    insert(child, parent, anchor) {
      child.parent = parent
      if (anchor) {
        const index = parent.children.indexOf(anchor)
        parent.children.splice(index < 0 ? parent.children.length : index, 0, child)
      } else {
        parent.children.push(child)
      }
    },
    remove(child) {
      const parent = child.parent
      if (!parent) return
      const index = parent.children.indexOf(child)
      if (index >= 0) parent.children.splice(index, 1)
      child.parent = null
    },
    createElement(type) {
      return makeNode(type)
    },
    createText(text) {
      return makeNode('#text', text)
    },
    createComment(text) {
      return makeNode('#comment', text)
    },
    setText(node, text) {
      node.text = text
    },
    setElementText(node, text) {
      node.text = text
      node.children = []
    },
    parentNode(node) {
      return node.parent ?? null
    },
    nextSibling(node) {
      const parent = node.parent
      if (!parent) return null
      const index = parent.children.indexOf(node)
      return index < 0 ? null : parent.children[index + 1] ?? null
    },
    querySelector() {
      return null
    },
    setScopeId() {},
    cloneNode(node) {
      return {
        ...node,
        props: { ...node.props },
        children: node.children.map((child) => ops.cloneNode(child)),
        parent: null,
      }
    },
    insertStaticContent(content, parent, anchor) {
      const node = makeNode('#static', content)
      ops.insert(node, parent, anchor)
      return [node, node]
    },
  }
  return {
    ops,
    createRoot() {
      return makeNode('#root')
    },
  }
}

export function mountDayComponent(component, props = {}) {
  if (!component || typeof component.setup !== 'function') {
    throw new TypeError('mountDayComponent expects a component with setup')
  }
  const emitted = []
  let state
  const mountedComponent = {
    ...component,
    setup(componentProps, context) {
      const setupContext = new Proxy(context, {
        get(target, key, receiver) {
          if (key === 'emit') {
            return (...args) => {
              emitted.push(args)
              return target.emit(...args)
            }
          }
          return Reflect.get(target, key, receiver)
        },
      })
      state = Reflect.apply(component.setup, component, [componentProps, setupContext])
      return state
    },
    render() {
      return null
    },
  }
  const host = createHost()
  const renderer = vue.createRenderer(host.ops)
  const app = renderer.createApp({
    render: () => vue.h(mountedComponent, { ...props }),
  })
  const root = host.createRoot()
  app.mount(root)
  let unmounted = false
  function unmount() {
    if (unmounted) return
    unmounted = true
    app.unmount()
  }
  return { state, emitted, app, root, unmount }
}
