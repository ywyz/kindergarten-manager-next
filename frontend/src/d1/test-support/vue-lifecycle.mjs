import * as vue from 'vue'

function createNode(type) {
  return { type, props: {}, children: [], parent: null }
}

const host = {
  patchProp(el, key, _previous, next) {
    el.props[key] = next
  },
  insert(child, parent, anchor) {
    child.parent = parent
    if (anchor) {
      const index = parent.children.indexOf(anchor)
      parent.children.splice(index < 0 ? parent.children.length : index, 0, child)
      return
    }
    parent.children.push(child)
  },
  remove(child) {
    const parent = child.parent
    if (!parent) return
    const index = parent.children.indexOf(child)
    if (index >= 0) parent.children.splice(index, 1)
    child.parent = null
  },
  createElement(type) {
    return createNode(type)
  },
  createText(text) {
    const node = createNode('#text')
    node.text = text
    return node
  },
  createComment(text) {
    const node = createNode('#comment')
    node.text = text
    return node
  },
  setText(node, text) {
    node.text = text
  },
  setElementText(node, text) {
    node.children = [{ ...createNode('#text'), text, parent: node }]
  },
  parentNode(node) {
    return node.parent ?? null
  },
  nextSibling(node) {
    const parent = node.parent
    if (!parent) return null
    return parent.children[parent.children.indexOf(node) + 1] ?? null
  },
  querySelector() {
    return null
  },
  setScopeId() {},
  cloneNode(node, deep) {
    return {
      ...node,
      props: { ...node.props },
      children: deep
        ? node.children.map((child) => host.cloneNode(child, true))
        : node.children,
    }
  },
  insertStaticContent() {
    return [null, null]
  },
}

const renderer = vue.createRenderer(host)

export function mountSetup(component, props, context = {}) {
  if (typeof component?.setup !== 'function') {
    throw new TypeError('mountSetup requires a component with a setup function')
  }
  const setupContext = {
    ...context,
    attrs: context.attrs ?? {},
    slots: context.slots ?? {},
    emit: context.emit ?? (() => undefined),
    expose: context.expose ?? (() => undefined),
  }
  let state
  const Root = {
    name: 'LifecycleTestHost',
    inheritAttrs: false,
    setup() {
      state = component.setup(props, setupContext)
      return () => null
    },
  }
  const app = renderer.createApp(Root)
  const container = host.createElement('root')
  app.mount(container)
  let unmounted = false
  return {
    state,
    unmount() {
      if (unmounted) return
      unmounted = true
      app.unmount()
      host.remove(container)
    },
  }
}
