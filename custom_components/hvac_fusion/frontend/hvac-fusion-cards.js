/**
 * @license
 * Copyright 2019 Google LLC
 * SPDX-License-Identifier: BSD-3-Clause
 */
var _a;
const t$2 = globalThis, e$2 = t$2.ShadowRoot && (void 0 === t$2.ShadyCSS || t$2.ShadyCSS.nativeShadow) && "adoptedStyleSheets" in Document.prototype && "replace" in CSSStyleSheet.prototype, s$2 = Symbol(), o$4 = /* @__PURE__ */ new WeakMap();
let n$3 = class n {
  constructor(t2, e2, o2) {
    if (this._$cssResult$ = true, o2 !== s$2) throw Error("CSSResult is not constructable. Use `unsafeCSS` or `css` instead.");
    this.cssText = t2, this.t = e2;
  }
  get styleSheet() {
    let t2 = this.o;
    const s2 = this.t;
    if (e$2 && void 0 === t2) {
      const e2 = void 0 !== s2 && 1 === s2.length;
      e2 && (t2 = o$4.get(s2)), void 0 === t2 && ((this.o = t2 = new CSSStyleSheet()).replaceSync(this.cssText), e2 && o$4.set(s2, t2));
    }
    return t2;
  }
  toString() {
    return this.cssText;
  }
};
const r$4 = (t2) => new n$3("string" == typeof t2 ? t2 : t2 + "", void 0, s$2), i$3 = (t2, ...e2) => {
  const o2 = 1 === t2.length ? t2[0] : e2.reduce((e3, s2, o3) => e3 + ((t3) => {
    if (true === t3._$cssResult$) return t3.cssText;
    if ("number" == typeof t3) return t3;
    throw Error("Value passed to 'css' function must be a 'css' function result: " + t3 + ". Use 'unsafeCSS' to pass non-literal values, but take care to ensure page security.");
  })(s2) + t2[o3 + 1], t2[0]);
  return new n$3(o2, t2, s$2);
}, S$1 = (s2, o2) => {
  if (e$2) s2.adoptedStyleSheets = o2.map((t2) => t2 instanceof CSSStyleSheet ? t2 : t2.styleSheet);
  else for (const e2 of o2) {
    const o3 = document.createElement("style"), n3 = t$2.litNonce;
    void 0 !== n3 && o3.setAttribute("nonce", n3), o3.textContent = e2.cssText, s2.appendChild(o3);
  }
}, c$2 = e$2 ? (t2) => t2 : (t2) => t2 instanceof CSSStyleSheet ? ((t3) => {
  let e2 = "";
  for (const s2 of t3.cssRules) e2 += s2.cssText;
  return r$4(e2);
})(t2) : t2;
/**
 * @license
 * Copyright 2017 Google LLC
 * SPDX-License-Identifier: BSD-3-Clause
 */
const { is: i$2, defineProperty: e$1, getOwnPropertyDescriptor: h$1, getOwnPropertyNames: r$3, getOwnPropertySymbols: o$3, getPrototypeOf: n$2 } = Object, a$1 = globalThis, c$1 = a$1.trustedTypes, l$1 = c$1 ? c$1.emptyScript : "", p$1 = a$1.reactiveElementPolyfillSupport, d$1 = (t2, s2) => t2, u$1 = { toAttribute(t2, s2) {
  switch (s2) {
    case Boolean:
      t2 = t2 ? l$1 : null;
      break;
    case Object:
    case Array:
      t2 = null == t2 ? t2 : JSON.stringify(t2);
  }
  return t2;
}, fromAttribute(t2, s2) {
  let i2 = t2;
  switch (s2) {
    case Boolean:
      i2 = null !== t2;
      break;
    case Number:
      i2 = null === t2 ? null : Number(t2);
      break;
    case Object:
    case Array:
      try {
        i2 = JSON.parse(t2);
      } catch (t3) {
        i2 = null;
      }
  }
  return i2;
} }, f$1 = (t2, s2) => !i$2(t2, s2), b$1 = { attribute: true, type: String, converter: u$1, reflect: false, useDefault: false, hasChanged: f$1 };
Symbol.metadata ?? (Symbol.metadata = Symbol("metadata")), a$1.litPropertyMetadata ?? (a$1.litPropertyMetadata = /* @__PURE__ */ new WeakMap());
let y$1 = class y extends HTMLElement {
  static addInitializer(t2) {
    this._$Ei(), (this.l ?? (this.l = [])).push(t2);
  }
  static get observedAttributes() {
    return this.finalize(), this._$Eh && [...this._$Eh.keys()];
  }
  static createProperty(t2, s2 = b$1) {
    if (s2.state && (s2.attribute = false), this._$Ei(), this.prototype.hasOwnProperty(t2) && ((s2 = Object.create(s2)).wrapped = true), this.elementProperties.set(t2, s2), !s2.noAccessor) {
      const i2 = Symbol(), h2 = this.getPropertyDescriptor(t2, i2, s2);
      void 0 !== h2 && e$1(this.prototype, t2, h2);
    }
  }
  static getPropertyDescriptor(t2, s2, i2) {
    const { get: e2, set: r2 } = h$1(this.prototype, t2) ?? { get() {
      return this[s2];
    }, set(t3) {
      this[s2] = t3;
    } };
    return { get: e2, set(s3) {
      const h2 = e2 == null ? void 0 : e2.call(this);
      r2 == null ? void 0 : r2.call(this, s3), this.requestUpdate(t2, h2, i2);
    }, configurable: true, enumerable: true };
  }
  static getPropertyOptions(t2) {
    return this.elementProperties.get(t2) ?? b$1;
  }
  static _$Ei() {
    if (this.hasOwnProperty(d$1("elementProperties"))) return;
    const t2 = n$2(this);
    t2.finalize(), void 0 !== t2.l && (this.l = [...t2.l]), this.elementProperties = new Map(t2.elementProperties);
  }
  static finalize() {
    if (this.hasOwnProperty(d$1("finalized"))) return;
    if (this.finalized = true, this._$Ei(), this.hasOwnProperty(d$1("properties"))) {
      const t3 = this.properties, s2 = [...r$3(t3), ...o$3(t3)];
      for (const i2 of s2) this.createProperty(i2, t3[i2]);
    }
    const t2 = this[Symbol.metadata];
    if (null !== t2) {
      const s2 = litPropertyMetadata.get(t2);
      if (void 0 !== s2) for (const [t3, i2] of s2) this.elementProperties.set(t3, i2);
    }
    this._$Eh = /* @__PURE__ */ new Map();
    for (const [t3, s2] of this.elementProperties) {
      const i2 = this._$Eu(t3, s2);
      void 0 !== i2 && this._$Eh.set(i2, t3);
    }
    this.elementStyles = this.finalizeStyles(this.styles);
  }
  static finalizeStyles(s2) {
    const i2 = [];
    if (Array.isArray(s2)) {
      const e2 = new Set(s2.flat(1 / 0).reverse());
      for (const s3 of e2) i2.unshift(c$2(s3));
    } else void 0 !== s2 && i2.push(c$2(s2));
    return i2;
  }
  static _$Eu(t2, s2) {
    const i2 = s2.attribute;
    return false === i2 ? void 0 : "string" == typeof i2 ? i2 : "string" == typeof t2 ? t2.toLowerCase() : void 0;
  }
  constructor() {
    super(), this._$Ep = void 0, this.isUpdatePending = false, this.hasUpdated = false, this._$Em = null, this._$Ev();
  }
  _$Ev() {
    var _a2;
    this._$ES = new Promise((t2) => this.enableUpdating = t2), this._$AL = /* @__PURE__ */ new Map(), this._$E_(), this.requestUpdate(), (_a2 = this.constructor.l) == null ? void 0 : _a2.forEach((t2) => t2(this));
  }
  addController(t2) {
    var _a2;
    (this._$EO ?? (this._$EO = /* @__PURE__ */ new Set())).add(t2), void 0 !== this.renderRoot && this.isConnected && ((_a2 = t2.hostConnected) == null ? void 0 : _a2.call(t2));
  }
  removeController(t2) {
    var _a2;
    (_a2 = this._$EO) == null ? void 0 : _a2.delete(t2);
  }
  _$E_() {
    const t2 = /* @__PURE__ */ new Map(), s2 = this.constructor.elementProperties;
    for (const i2 of s2.keys()) this.hasOwnProperty(i2) && (t2.set(i2, this[i2]), delete this[i2]);
    t2.size > 0 && (this._$Ep = t2);
  }
  createRenderRoot() {
    const t2 = this.shadowRoot ?? this.attachShadow(this.constructor.shadowRootOptions);
    return S$1(t2, this.constructor.elementStyles), t2;
  }
  connectedCallback() {
    var _a2;
    this.renderRoot ?? (this.renderRoot = this.createRenderRoot()), this.enableUpdating(true), (_a2 = this._$EO) == null ? void 0 : _a2.forEach((t2) => {
      var _a3;
      return (_a3 = t2.hostConnected) == null ? void 0 : _a3.call(t2);
    });
  }
  enableUpdating(t2) {
  }
  disconnectedCallback() {
    var _a2;
    (_a2 = this._$EO) == null ? void 0 : _a2.forEach((t2) => {
      var _a3;
      return (_a3 = t2.hostDisconnected) == null ? void 0 : _a3.call(t2);
    });
  }
  attributeChangedCallback(t2, s2, i2) {
    this._$AK(t2, i2);
  }
  _$ET(t2, s2) {
    var _a2;
    const i2 = this.constructor.elementProperties.get(t2), e2 = this.constructor._$Eu(t2, i2);
    if (void 0 !== e2 && true === i2.reflect) {
      const h2 = (void 0 !== ((_a2 = i2.converter) == null ? void 0 : _a2.toAttribute) ? i2.converter : u$1).toAttribute(s2, i2.type);
      this._$Em = t2, null == h2 ? this.removeAttribute(e2) : this.setAttribute(e2, h2), this._$Em = null;
    }
  }
  _$AK(t2, s2) {
    var _a2, _b;
    const i2 = this.constructor, e2 = i2._$Eh.get(t2);
    if (void 0 !== e2 && this._$Em !== e2) {
      const t3 = i2.getPropertyOptions(e2), h2 = "function" == typeof t3.converter ? { fromAttribute: t3.converter } : void 0 !== ((_a2 = t3.converter) == null ? void 0 : _a2.fromAttribute) ? t3.converter : u$1;
      this._$Em = e2;
      const r2 = h2.fromAttribute(s2, t3.type);
      this[e2] = r2 ?? ((_b = this._$Ej) == null ? void 0 : _b.get(e2)) ?? r2, this._$Em = null;
    }
  }
  requestUpdate(t2, s2, i2, e2 = false, h2) {
    var _a2;
    if (void 0 !== t2) {
      const r2 = this.constructor;
      if (false === e2 && (h2 = this[t2]), i2 ?? (i2 = r2.getPropertyOptions(t2)), !((i2.hasChanged ?? f$1)(h2, s2) || i2.useDefault && i2.reflect && h2 === ((_a2 = this._$Ej) == null ? void 0 : _a2.get(t2)) && !this.hasAttribute(r2._$Eu(t2, i2)))) return;
      this.C(t2, s2, i2);
    }
    false === this.isUpdatePending && (this._$ES = this._$EP());
  }
  C(t2, s2, { useDefault: i2, reflect: e2, wrapped: h2 }, r2) {
    i2 && !(this._$Ej ?? (this._$Ej = /* @__PURE__ */ new Map())).has(t2) && (this._$Ej.set(t2, r2 ?? s2 ?? this[t2]), true !== h2 || void 0 !== r2) || (this._$AL.has(t2) || (this.hasUpdated || i2 || (s2 = void 0), this._$AL.set(t2, s2)), true === e2 && this._$Em !== t2 && (this._$Eq ?? (this._$Eq = /* @__PURE__ */ new Set())).add(t2));
  }
  async _$EP() {
    this.isUpdatePending = true;
    try {
      await this._$ES;
    } catch (t3) {
      Promise.reject(t3);
    }
    const t2 = this.scheduleUpdate();
    return null != t2 && await t2, !this.isUpdatePending;
  }
  scheduleUpdate() {
    return this.performUpdate();
  }
  performUpdate() {
    var _a2;
    if (!this.isUpdatePending) return;
    if (!this.hasUpdated) {
      if (this.renderRoot ?? (this.renderRoot = this.createRenderRoot()), this._$Ep) {
        for (const [t4, s3] of this._$Ep) this[t4] = s3;
        this._$Ep = void 0;
      }
      const t3 = this.constructor.elementProperties;
      if (t3.size > 0) for (const [s3, i2] of t3) {
        const { wrapped: t4 } = i2, e2 = this[s3];
        true !== t4 || this._$AL.has(s3) || void 0 === e2 || this.C(s3, void 0, i2, e2);
      }
    }
    let t2 = false;
    const s2 = this._$AL;
    try {
      t2 = this.shouldUpdate(s2), t2 ? (this.willUpdate(s2), (_a2 = this._$EO) == null ? void 0 : _a2.forEach((t3) => {
        var _a3;
        return (_a3 = t3.hostUpdate) == null ? void 0 : _a3.call(t3);
      }), this.update(s2)) : this._$EM();
    } catch (s3) {
      throw t2 = false, this._$EM(), s3;
    }
    t2 && this._$AE(s2);
  }
  willUpdate(t2) {
  }
  _$AE(t2) {
    var _a2;
    (_a2 = this._$EO) == null ? void 0 : _a2.forEach((t3) => {
      var _a3;
      return (_a3 = t3.hostUpdated) == null ? void 0 : _a3.call(t3);
    }), this.hasUpdated || (this.hasUpdated = true, this.firstUpdated(t2)), this.updated(t2);
  }
  _$EM() {
    this._$AL = /* @__PURE__ */ new Map(), this.isUpdatePending = false;
  }
  get updateComplete() {
    return this.getUpdateComplete();
  }
  getUpdateComplete() {
    return this._$ES;
  }
  shouldUpdate(t2) {
    return true;
  }
  update(t2) {
    this._$Eq && (this._$Eq = this._$Eq.forEach((t3) => this._$ET(t3, this[t3]))), this._$EM();
  }
  updated(t2) {
  }
  firstUpdated(t2) {
  }
};
y$1.elementStyles = [], y$1.shadowRootOptions = { mode: "open" }, y$1[d$1("elementProperties")] = /* @__PURE__ */ new Map(), y$1[d$1("finalized")] = /* @__PURE__ */ new Map(), p$1 == null ? void 0 : p$1({ ReactiveElement: y$1 }), (a$1.reactiveElementVersions ?? (a$1.reactiveElementVersions = [])).push("2.1.2");
/**
 * @license
 * Copyright 2017 Google LLC
 * SPDX-License-Identifier: BSD-3-Clause
 */
const t$1 = globalThis, i$1 = (t2) => t2, s$1 = t$1.trustedTypes, e = s$1 ? s$1.createPolicy("lit-html", { createHTML: (t2) => t2 }) : void 0, h = "$lit$", o$2 = `lit$${Math.random().toFixed(9).slice(2)}$`, n$1 = "?" + o$2, r$2 = `<${n$1}>`, l = document, c = () => l.createComment(""), a = (t2) => null === t2 || "object" != typeof t2 && "function" != typeof t2, u = Array.isArray, d = (t2) => u(t2) || "function" == typeof (t2 == null ? void 0 : t2[Symbol.iterator]), f = "[ 	\n\f\r]", v = /<(?:(!--|\/[^a-zA-Z])|(\/?[a-zA-Z][^>\s]*)|(\/?$))/g, _ = /-->/g, m = />/g, p = RegExp(`>|${f}(?:([^\\s"'>=/]+)(${f}*=${f}*(?:[^ 	
\f\r"'\`<>=]|("|')|))|$)`, "g"), g = /'/g, $ = /"/g, y2 = /^(?:script|style|textarea|title)$/i, x = (t2) => (i2, ...s2) => ({ _$litType$: t2, strings: i2, values: s2 }), b = x(1), E = Symbol.for("lit-noChange"), A = Symbol.for("lit-nothing"), C = /* @__PURE__ */ new WeakMap(), P = l.createTreeWalker(l, 129);
function V(t2, i2) {
  if (!u(t2) || !t2.hasOwnProperty("raw")) throw Error("invalid template strings array");
  return void 0 !== e ? e.createHTML(i2) : i2;
}
const N = (t2, i2) => {
  const s2 = t2.length - 1, e2 = [];
  let n3, l2 = 2 === i2 ? "<svg>" : 3 === i2 ? "<math>" : "", c2 = v;
  for (let i3 = 0; i3 < s2; i3++) {
    const s3 = t2[i3];
    let a2, u2, d2 = -1, f2 = 0;
    for (; f2 < s3.length && (c2.lastIndex = f2, u2 = c2.exec(s3), null !== u2); ) f2 = c2.lastIndex, c2 === v ? "!--" === u2[1] ? c2 = _ : void 0 !== u2[1] ? c2 = m : void 0 !== u2[2] ? (y2.test(u2[2]) && (n3 = RegExp("</" + u2[2], "g")), c2 = p) : void 0 !== u2[3] && (c2 = p) : c2 === p ? ">" === u2[0] ? (c2 = n3 ?? v, d2 = -1) : void 0 === u2[1] ? d2 = -2 : (d2 = c2.lastIndex - u2[2].length, a2 = u2[1], c2 = void 0 === u2[3] ? p : '"' === u2[3] ? $ : g) : c2 === $ || c2 === g ? c2 = p : c2 === _ || c2 === m ? c2 = v : (c2 = p, n3 = void 0);
    const x2 = c2 === p && t2[i3 + 1].startsWith("/>") ? " " : "";
    l2 += c2 === v ? s3 + r$2 : d2 >= 0 ? (e2.push(a2), s3.slice(0, d2) + h + s3.slice(d2) + o$2 + x2) : s3 + o$2 + (-2 === d2 ? i3 : x2);
  }
  return [V(t2, l2 + (t2[s2] || "<?>") + (2 === i2 ? "</svg>" : 3 === i2 ? "</math>" : "")), e2];
};
class S {
  constructor({ strings: t2, _$litType$: i2 }, e2) {
    let r2;
    this.parts = [];
    let l2 = 0, a2 = 0;
    const u2 = t2.length - 1, d2 = this.parts, [f2, v2] = N(t2, i2);
    if (this.el = S.createElement(f2, e2), P.currentNode = this.el.content, 2 === i2 || 3 === i2) {
      const t3 = this.el.content.firstChild;
      t3.replaceWith(...t3.childNodes);
    }
    for (; null !== (r2 = P.nextNode()) && d2.length < u2; ) {
      if (1 === r2.nodeType) {
        if (r2.hasAttributes()) for (const t3 of r2.getAttributeNames()) if (t3.endsWith(h)) {
          const i3 = v2[a2++], s2 = r2.getAttribute(t3).split(o$2), e3 = /([.?@])?(.*)/.exec(i3);
          d2.push({ type: 1, index: l2, name: e3[2], strings: s2, ctor: "." === e3[1] ? I : "?" === e3[1] ? L : "@" === e3[1] ? z : H }), r2.removeAttribute(t3);
        } else t3.startsWith(o$2) && (d2.push({ type: 6, index: l2 }), r2.removeAttribute(t3));
        if (y2.test(r2.tagName)) {
          const t3 = r2.textContent.split(o$2), i3 = t3.length - 1;
          if (i3 > 0) {
            r2.textContent = s$1 ? s$1.emptyScript : "";
            for (let s2 = 0; s2 < i3; s2++) r2.append(t3[s2], c()), P.nextNode(), d2.push({ type: 2, index: ++l2 });
            r2.append(t3[i3], c());
          }
        }
      } else if (8 === r2.nodeType) if (r2.data === n$1) d2.push({ type: 2, index: l2 });
      else {
        let t3 = -1;
        for (; -1 !== (t3 = r2.data.indexOf(o$2, t3 + 1)); ) d2.push({ type: 7, index: l2 }), t3 += o$2.length - 1;
      }
      l2++;
    }
  }
  static createElement(t2, i2) {
    const s2 = l.createElement("template");
    return s2.innerHTML = t2, s2;
  }
}
function M(t2, i2, s2 = t2, e2) {
  var _a2, _b;
  if (i2 === E) return i2;
  let h2 = void 0 !== e2 ? (_a2 = s2._$Co) == null ? void 0 : _a2[e2] : s2._$Cl;
  const o2 = a(i2) ? void 0 : i2._$litDirective$;
  return (h2 == null ? void 0 : h2.constructor) !== o2 && ((_b = h2 == null ? void 0 : h2._$AO) == null ? void 0 : _b.call(h2, false), void 0 === o2 ? h2 = void 0 : (h2 = new o2(t2), h2._$AT(t2, s2, e2)), void 0 !== e2 ? (s2._$Co ?? (s2._$Co = []))[e2] = h2 : s2._$Cl = h2), void 0 !== h2 && (i2 = M(t2, h2._$AS(t2, i2.values), h2, e2)), i2;
}
class R {
  constructor(t2, i2) {
    this._$AV = [], this._$AN = void 0, this._$AD = t2, this._$AM = i2;
  }
  get parentNode() {
    return this._$AM.parentNode;
  }
  get _$AU() {
    return this._$AM._$AU;
  }
  u(t2) {
    const { el: { content: i2 }, parts: s2 } = this._$AD, e2 = ((t2 == null ? void 0 : t2.creationScope) ?? l).importNode(i2, true);
    P.currentNode = e2;
    let h2 = P.nextNode(), o2 = 0, n3 = 0, r2 = s2[0];
    for (; void 0 !== r2; ) {
      if (o2 === r2.index) {
        let i3;
        2 === r2.type ? i3 = new k(h2, h2.nextSibling, this, t2) : 1 === r2.type ? i3 = new r2.ctor(h2, r2.name, r2.strings, this, t2) : 6 === r2.type && (i3 = new Z(h2, this, t2)), this._$AV.push(i3), r2 = s2[++n3];
      }
      o2 !== (r2 == null ? void 0 : r2.index) && (h2 = P.nextNode(), o2++);
    }
    return P.currentNode = l, e2;
  }
  p(t2) {
    let i2 = 0;
    for (const s2 of this._$AV) void 0 !== s2 && (void 0 !== s2.strings ? (s2._$AI(t2, s2, i2), i2 += s2.strings.length - 2) : s2._$AI(t2[i2])), i2++;
  }
}
class k {
  get _$AU() {
    var _a2;
    return ((_a2 = this._$AM) == null ? void 0 : _a2._$AU) ?? this._$Cv;
  }
  constructor(t2, i2, s2, e2) {
    this.type = 2, this._$AH = A, this._$AN = void 0, this._$AA = t2, this._$AB = i2, this._$AM = s2, this.options = e2, this._$Cv = (e2 == null ? void 0 : e2.isConnected) ?? true;
  }
  get parentNode() {
    let t2 = this._$AA.parentNode;
    const i2 = this._$AM;
    return void 0 !== i2 && 11 === (t2 == null ? void 0 : t2.nodeType) && (t2 = i2.parentNode), t2;
  }
  get startNode() {
    return this._$AA;
  }
  get endNode() {
    return this._$AB;
  }
  _$AI(t2, i2 = this) {
    t2 = M(this, t2, i2), a(t2) ? t2 === A || null == t2 || "" === t2 ? (this._$AH !== A && this._$AR(), this._$AH = A) : t2 !== this._$AH && t2 !== E && this._(t2) : void 0 !== t2._$litType$ ? this.$(t2) : void 0 !== t2.nodeType ? this.T(t2) : d(t2) ? this.k(t2) : this._(t2);
  }
  O(t2) {
    return this._$AA.parentNode.insertBefore(t2, this._$AB);
  }
  T(t2) {
    this._$AH !== t2 && (this._$AR(), this._$AH = this.O(t2));
  }
  _(t2) {
    this._$AH !== A && a(this._$AH) ? this._$AA.nextSibling.data = t2 : this.T(l.createTextNode(t2)), this._$AH = t2;
  }
  $(t2) {
    var _a2;
    const { values: i2, _$litType$: s2 } = t2, e2 = "number" == typeof s2 ? this._$AC(t2) : (void 0 === s2.el && (s2.el = S.createElement(V(s2.h, s2.h[0]), this.options)), s2);
    if (((_a2 = this._$AH) == null ? void 0 : _a2._$AD) === e2) this._$AH.p(i2);
    else {
      const t3 = new R(e2, this), s3 = t3.u(this.options);
      t3.p(i2), this.T(s3), this._$AH = t3;
    }
  }
  _$AC(t2) {
    let i2 = C.get(t2.strings);
    return void 0 === i2 && C.set(t2.strings, i2 = new S(t2)), i2;
  }
  k(t2) {
    u(this._$AH) || (this._$AH = [], this._$AR());
    const i2 = this._$AH;
    let s2, e2 = 0;
    for (const h2 of t2) e2 === i2.length ? i2.push(s2 = new k(this.O(c()), this.O(c()), this, this.options)) : s2 = i2[e2], s2._$AI(h2), e2++;
    e2 < i2.length && (this._$AR(s2 && s2._$AB.nextSibling, e2), i2.length = e2);
  }
  _$AR(t2 = this._$AA.nextSibling, s2) {
    var _a2;
    for ((_a2 = this._$AP) == null ? void 0 : _a2.call(this, false, true, s2); t2 !== this._$AB; ) {
      const s3 = i$1(t2).nextSibling;
      i$1(t2).remove(), t2 = s3;
    }
  }
  setConnected(t2) {
    var _a2;
    void 0 === this._$AM && (this._$Cv = t2, (_a2 = this._$AP) == null ? void 0 : _a2.call(this, t2));
  }
}
class H {
  get tagName() {
    return this.element.tagName;
  }
  get _$AU() {
    return this._$AM._$AU;
  }
  constructor(t2, i2, s2, e2, h2) {
    this.type = 1, this._$AH = A, this._$AN = void 0, this.element = t2, this.name = i2, this._$AM = e2, this.options = h2, s2.length > 2 || "" !== s2[0] || "" !== s2[1] ? (this._$AH = Array(s2.length - 1).fill(new String()), this.strings = s2) : this._$AH = A;
  }
  _$AI(t2, i2 = this, s2, e2) {
    const h2 = this.strings;
    let o2 = false;
    if (void 0 === h2) t2 = M(this, t2, i2, 0), o2 = !a(t2) || t2 !== this._$AH && t2 !== E, o2 && (this._$AH = t2);
    else {
      const e3 = t2;
      let n3, r2;
      for (t2 = h2[0], n3 = 0; n3 < h2.length - 1; n3++) r2 = M(this, e3[s2 + n3], i2, n3), r2 === E && (r2 = this._$AH[n3]), o2 || (o2 = !a(r2) || r2 !== this._$AH[n3]), r2 === A ? t2 = A : t2 !== A && (t2 += (r2 ?? "") + h2[n3 + 1]), this._$AH[n3] = r2;
    }
    o2 && !e2 && this.j(t2);
  }
  j(t2) {
    t2 === A ? this.element.removeAttribute(this.name) : this.element.setAttribute(this.name, t2 ?? "");
  }
}
class I extends H {
  constructor() {
    super(...arguments), this.type = 3;
  }
  j(t2) {
    this.element[this.name] = t2 === A ? void 0 : t2;
  }
}
class L extends H {
  constructor() {
    super(...arguments), this.type = 4;
  }
  j(t2) {
    this.element.toggleAttribute(this.name, !!t2 && t2 !== A);
  }
}
class z extends H {
  constructor(t2, i2, s2, e2, h2) {
    super(t2, i2, s2, e2, h2), this.type = 5;
  }
  _$AI(t2, i2 = this) {
    if ((t2 = M(this, t2, i2, 0) ?? A) === E) return;
    const s2 = this._$AH, e2 = t2 === A && s2 !== A || t2.capture !== s2.capture || t2.once !== s2.once || t2.passive !== s2.passive, h2 = t2 !== A && (s2 === A || e2);
    e2 && this.element.removeEventListener(this.name, this, s2), h2 && this.element.addEventListener(this.name, this, t2), this._$AH = t2;
  }
  handleEvent(t2) {
    var _a2;
    "function" == typeof this._$AH ? this._$AH.call(((_a2 = this.options) == null ? void 0 : _a2.host) ?? this.element, t2) : this._$AH.handleEvent(t2);
  }
}
class Z {
  constructor(t2, i2, s2) {
    this.element = t2, this.type = 6, this._$AN = void 0, this._$AM = i2, this.options = s2;
  }
  get _$AU() {
    return this._$AM._$AU;
  }
  _$AI(t2) {
    M(this, t2);
  }
}
const B = t$1.litHtmlPolyfillSupport;
B == null ? void 0 : B(S, k), (t$1.litHtmlVersions ?? (t$1.litHtmlVersions = [])).push("3.3.3");
const D = (t2, i2, s2) => {
  const e2 = (s2 == null ? void 0 : s2.renderBefore) ?? i2;
  let h2 = e2._$litPart$;
  if (void 0 === h2) {
    const t3 = (s2 == null ? void 0 : s2.renderBefore) ?? null;
    e2._$litPart$ = h2 = new k(i2.insertBefore(c(), t3), t3, void 0, s2 ?? {});
  }
  return h2._$AI(t2), h2;
};
/**
 * @license
 * Copyright 2017 Google LLC
 * SPDX-License-Identifier: BSD-3-Clause
 */
const s = globalThis;
class i extends y$1 {
  constructor() {
    super(...arguments), this.renderOptions = { host: this }, this._$Do = void 0;
  }
  createRenderRoot() {
    var _a2;
    const t2 = super.createRenderRoot();
    return (_a2 = this.renderOptions).renderBefore ?? (_a2.renderBefore = t2.firstChild), t2;
  }
  update(t2) {
    const r2 = this.render();
    this.hasUpdated || (this.renderOptions.isConnected = this.isConnected), super.update(t2), this._$Do = D(r2, this.renderRoot, this.renderOptions);
  }
  connectedCallback() {
    var _a2;
    super.connectedCallback(), (_a2 = this._$Do) == null ? void 0 : _a2.setConnected(true);
  }
  disconnectedCallback() {
    var _a2;
    super.disconnectedCallback(), (_a2 = this._$Do) == null ? void 0 : _a2.setConnected(false);
  }
  render() {
    return E;
  }
}
i._$litElement$ = true, i["finalized"] = true, (_a = s.litElementHydrateSupport) == null ? void 0 : _a.call(s, { LitElement: i });
const o$1 = s.litElementPolyfillSupport;
o$1 == null ? void 0 : o$1({ LitElement: i });
(s.litElementVersions ?? (s.litElementVersions = [])).push("4.2.2");
/**
 * @license
 * Copyright 2017 Google LLC
 * SPDX-License-Identifier: BSD-3-Clause
 */
const t = (t2) => (e2, o2) => {
  void 0 !== o2 ? o2.addInitializer(() => {
    customElements.define(t2, e2);
  }) : customElements.define(t2, e2);
};
/**
 * @license
 * Copyright 2017 Google LLC
 * SPDX-License-Identifier: BSD-3-Clause
 */
const o = { attribute: true, type: String, converter: u$1, reflect: false, hasChanged: f$1 }, r$1 = (t2 = o, e2, r2) => {
  const { kind: n3, metadata: i2 } = r2;
  let s2 = globalThis.litPropertyMetadata.get(i2);
  if (void 0 === s2 && globalThis.litPropertyMetadata.set(i2, s2 = /* @__PURE__ */ new Map()), "setter" === n3 && ((t2 = Object.create(t2)).wrapped = true), s2.set(r2.name, t2), "accessor" === n3) {
    const { name: o2 } = r2;
    return { set(r3) {
      const n4 = e2.get.call(this);
      e2.set.call(this, r3), this.requestUpdate(o2, n4, t2, true, r3);
    }, init(e3) {
      return void 0 !== e3 && this.C(o2, void 0, t2, e3), e3;
    } };
  }
  if ("setter" === n3) {
    const { name: o2 } = r2;
    return function(r3) {
      const n4 = this[o2];
      e2.call(this, r3), this.requestUpdate(o2, n4, t2, true, r3);
    };
  }
  throw Error("Unsupported decorator location: " + n3);
};
function n2(t2) {
  return (e2, o2) => "object" == typeof o2 ? r$1(t2, e2, o2) : ((t3, e3, o3) => {
    const r2 = e3.hasOwnProperty(o3);
    return e3.constructor.createProperty(o3, t3), r2 ? Object.getOwnPropertyDescriptor(e3, o3) : void 0;
  })(t2, e2, o2);
}
/**
 * @license
 * Copyright 2017 Google LLC
 * SPDX-License-Identifier: BSD-3-Clause
 */
function r(r2) {
  return n2({ ...r2, state: true, attribute: false });
}
const DAYS_OF_WEEK = [
  "monday",
  "tuesday",
  "wednesday",
  "thursday",
  "friday",
  "saturday",
  "sunday"
];
const DAY_LABELS = {
  monday: { short: "Mon", full: "Monday" },
  tuesday: { short: "Tue", full: "Tuesday" },
  wednesday: { short: "Wed", full: "Wednesday" },
  thursday: { short: "Thu", full: "Thursday" },
  friday: { short: "Fri", full: "Friday" },
  saturday: { short: "Sat", full: "Saturday" },
  sunday: { short: "Sun", full: "Sunday" }
};
const DispatchEfficiencyStatus = {
  OPTIMIZED: "optimized",
  RAPID_RECOVERY: "rapid_recovery",
  SUBOPTIMAL: "suboptimal"
};
const ProducerState = {
  IDLE: "idle",
  HEATING: "heating",
  COOLING: "cooling",
  ACTIVE: "active",
  LOCKED_OUT: "locked_out"
};
const ProducerType = {
  INVERTER_HEAT_PUMP: "inverter_heat_pump",
  MODULATING_BOILER: "modulating_boiler"
};
const DEFAULT_STATUS_DIAGNOSTICS = [
  "phase",
  "active_producer",
  "rapid_recovery",
  "economic_crossover_temp",
  "temp_confidence_range",
  "temp_sensor_contributions",
  "explanation",
  "window_open"
];
const DEFAULT_SYSTEM_DIAGNOSTICS = [
  "system_phase",
  "outdoor_temp_source",
  "dispatch_overhead_reason",
  "control_enabled",
  "heat_pump",
  "auxiliary_producer"
];
function timeStringToMinutes(timeStr) {
  if (!timeStr) return 0;
  const parts = timeStr.split(":").map((p2) => parseInt(p2, 10));
  const hours = parts[0] || 0;
  const minutes = parts[1] || 0;
  return Math.min(1440, Math.max(0, hours * 60 + minutes));
}
function minutesToTimeString(minutes) {
  const clamped = Math.min(1440, Math.max(0, Math.round(minutes)));
  const hours = Math.floor(clamped / 60);
  const mins = clamped % 60;
  return `${String(hours).padStart(2, "0")}:${String(mins).padStart(2, "0")}:00`;
}
function formatTimeDisplay(minutes, use24Hour = true) {
  const clamped = Math.min(1440, Math.max(0, Math.round(minutes)));
  const hours = Math.floor(clamped / 60);
  const mins = clamped % 60;
  if (use24Hour) {
    return `${String(hours).padStart(2, "0")}:${String(mins).padStart(2, "0")}`;
  }
  const period = hours >= 12 && hours < 24 ? "PM" : "AM";
  const displayHours = hours % 12 === 0 ? 12 : hours % 12;
  return `${displayHours}:${String(mins).padStart(2, "0")} ${period}`;
}
function snapMinutes(minutes, stepSize = 15) {
  const rounded = Math.round(minutes / stepSize) * stepSize;
  return Math.min(1440, Math.max(0, rounded));
}
let syncChannel = null;
try {
  if (typeof BroadcastChannel !== "undefined") {
    syncChannel = new BroadcastChannel("ha-schedule-sync-bus");
  }
} catch {
}
let activeSubscribers = 0;
let pollTimer = null;
const lastKnownHashes = /* @__PURE__ */ new Map();
let latestHass = null;
async function checkSchedulesForChanges() {
  if (!latestHass) return;
  if (typeof document !== "undefined" && document.hidden) return;
  try {
    const list = await latestHass.callWS({ type: "schedule/list" });
    if (!list) return;
    for (const item of list) {
      const currentHash = JSON.stringify(item);
      const prevHash = lastKnownHashes.get(item.id);
      if (prevHash && prevHash !== currentHash) {
        lastKnownHashes.set(item.id, currentHash);
        notifyScheduleUpdated(item.id);
      } else {
        lastKnownHashes.set(item.id, currentHash);
      }
    }
  } catch {
  }
}
function startPolling() {
  if (pollTimer) return;
  pollTimer = setInterval(checkSchedulesForChanges, 15e3);
}
function stopPolling() {
  if (pollTimer) {
    clearInterval(pollTimer);
    pollTimer = null;
  }
}
if (typeof document !== "undefined") {
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && activeSubscribers > 0) {
      checkSchedulesForChanges();
    }
  });
}
function notifyScheduleUpdated(scheduleId) {
  if (typeof window !== "undefined") {
    window.dispatchEvent(
      new CustomEvent("ha-schedule-updated", {
        detail: { scheduleId }
      })
    );
  }
  if (syncChannel) {
    try {
      syncChannel.postMessage({ type: "schedule-updated", scheduleId });
    } catch {
    }
  }
}
function subscribeScheduleUpdates(callback) {
  activeSubscribers++;
  startPolling();
  const windowHandler = (e2) => {
    const detail = e2.detail;
    callback(detail == null ? void 0 : detail.scheduleId);
  };
  const channelHandler = (e2) => {
    var _a2, _b;
    if (((_a2 = e2.data) == null ? void 0 : _a2.type) === "schedule-updated") {
      callback((_b = e2.data) == null ? void 0 : _b.scheduleId);
    }
  };
  if (typeof window !== "undefined") {
    window.addEventListener("ha-schedule-updated", windowHandler);
  }
  if (syncChannel) {
    syncChannel.addEventListener("message", channelHandler);
  }
  return () => {
    activeSubscribers = Math.max(0, activeSubscribers - 1);
    if (activeSubscribers === 0) {
      stopPolling();
    }
    if (typeof window !== "undefined") {
      window.removeEventListener("ha-schedule-updated", windowHandler);
    }
    if (syncChannel) {
      syncChannel.removeEventListener("message", channelHandler);
    }
  };
}
async function fetchScheduleList(hass) {
  latestHass = hass;
  try {
    const list = await hass.callWS({ type: "schedule/list" });
    if (list) {
      for (const item of list) {
        const currentHash = JSON.stringify(item);
        const prevHash = lastKnownHashes.get(item.id);
        lastKnownHashes.set(item.id, currentHash);
        if (prevHash && prevHash !== currentHash) {
          notifyScheduleUpdated(item.id);
        }
      }
    }
    return list || [];
  } catch (err) {
    console.warn("[schedule-preset-card] Failed to fetch schedule list via WebSocket:", err);
    return [];
  }
}
async function updateHASchedule(hass, scheduleId, name, days, icon) {
  latestHass = hass;
  const payload = {
    type: "schedule/update",
    schedule_id: scheduleId,
    name,
    ...days
  };
  if (icon) {
    payload.icon = icon;
  }
  await hass.callWS(payload);
  const simulated = { id: scheduleId, name, icon, ...days };
  lastKnownHashes.set(scheduleId, JSON.stringify(simulated));
  notifyScheduleUpdated(scheduleId);
}
function isClimatePayload(data) {
  if (!data || typeof data !== "object") return false;
  return data.hvac_mode !== void 0 || data.mode !== void 0 || data.heat_to !== void 0 || data.cool_to !== void 0 || data.target_temp_low !== void 0 || data.target_temp_high !== void 0 || data.temperature !== void 0;
}
function isForeignSchedule(scheduleItem) {
  if (!scheduleItem) return false;
  let totalBlocks = 0;
  let climateBlocks = 0;
  for (const day of DAYS_OF_WEEK) {
    const rawBlocks = scheduleItem[day] || [];
    totalBlocks += rawBlocks.length;
    for (const b2 of rawBlocks) {
      if (isClimatePayload(b2.data)) {
        climateBlocks++;
      }
    }
  }
  if (totalBlocks === 0) return false;
  return climateBlocks === 0;
}
async function findScheduleInList(list, entityId, hass) {
  if (!list || list.length === 0 || !entityId) return void 0;
  const fullEntityId = entityId.startsWith("schedule.") ? entityId : `schedule.${entityId}`;
  const shortId = entityId.replace(/^schedule\./, "");
  const direct = list.find((s2) => s2.id === fullEntityId || s2.id === shortId);
  if (direct) return direct;
  if (hass) {
    try {
      const entry = await hass.callWS({
        type: "config/entity_registry/get",
        entity_id: fullEntityId
      });
      if (entry == null ? void 0 : entry.unique_id) {
        const match = list.find((s2) => s2.id === entry.unique_id);
        if (match) return match;
      }
    } catch {
    }
  }
  return void 0;
}
function convertToInternalBlocks(scheduleItem) {
  const result = {
    monday: [],
    tuesday: [],
    wednesday: [],
    thursday: [],
    friday: [],
    saturday: [],
    sunday: []
  };
  if (!scheduleItem) return result;
  for (const day of DAYS_OF_WEEK) {
    const rawBlocks = scheduleItem[day] || [];
    result[day] = rawBlocks.map((b2, index) => {
      const data = b2.data || {};
      const hasClimate = isClimatePayload(data);
      const mode = (data.hvac_mode || data.mode || (hasClimate ? "heat_cool" : "off")).toLowerCase();
      const heat = data.heat_to ?? data.target_temp_low ?? data.temperature ?? 68;
      const cool = data.cool_to ?? data.target_temp_high ?? 74;
      return {
        id: `${day}_block_${index}_${Date.now()}`,
        day,
        startMinutes: timeStringToMinutes(b2.from),
        endMinutes: timeStringToMinutes(b2.to),
        hvac_mode: ["heat_cool", "heat", "cool", "off"].includes(mode) ? mode : "heat_cool",
        heat_to: Number(heat),
        cool_to: Number(cool),
        isGeneric: !hasClimate,
        originalData: data
      };
    });
  }
  return result;
}
function convertToHABlocks(blocksByDay) {
  const result = {
    monday: [],
    tuesday: [],
    wednesday: [],
    thursday: [],
    friday: [],
    saturday: [],
    sunday: []
  };
  for (const day of DAYS_OF_WEEK) {
    const valid = blocksByDay[day].filter((b2) => b2.endMinutes > b2.startMinutes);
    valid.sort((a2, b2) => a2.startMinutes - b2.startMinutes);
    const sanitized = [];
    for (const b2 of valid) {
      if (sanitized.length > 0) {
        const prev = sanitized[sanitized.length - 1];
        if (prev.endMinutes > b2.startMinutes) {
          prev.endMinutes = b2.startMinutes;
          if (prev.endMinutes <= prev.startMinutes) {
            sanitized.pop();
          }
        }
      }
      if (b2.endMinutes > b2.startMinutes) {
        sanitized.push({ ...b2 });
      }
    }
    result[day] = sanitized.map((block) => {
      const dataPayload = {
        ...block.originalData || {},
        hvac_mode: block.hvac_mode
      };
      if (block.hvac_mode === "heat_cool") {
        dataPayload.heat_to = block.heat_to;
        dataPayload.cool_to = block.cool_to;
      } else if (block.hvac_mode === "heat") {
        dataPayload.heat_to = block.heat_to;
        delete dataPayload.cool_to;
      } else if (block.hvac_mode === "cool") {
        dataPayload.cool_to = block.cool_to;
        delete dataPayload.heat_to;
      } else if (block.hvac_mode === "off") {
        delete dataPayload.heat_to;
        delete dataPayload.cool_to;
      }
      return {
        from: minutesToTimeString(block.startMinutes),
        to: minutesToTimeString(block.endMinutes),
        data: dataPayload
      };
    });
  }
  return result;
}
function clamp(val, min, max) {
  return Math.min(max, Math.max(min, val));
}
function interpolateHsl(h1, s1, l1, h2, s2, l2, t2) {
  const h3 = h1 + (h2 - h1) * t2;
  const s3 = s1 + (s2 - s1) * t2;
  const l3 = l1 + (l2 - l1) * t2;
  return `hsl(${Math.round(h3)}, ${Math.round(s3)}%, ${Math.round(l3)}%)`;
}
function getHeatColor(temp, unit = "°F") {
  const minTemp = unit === "°C" ? 10 : 50;
  const maxTemp = unit === "°C" ? 24 : 75;
  const t2 = clamp((temp - minTemp) / (maxTemp - minTemp), 0, 1);
  return interpolateHsl(34, 90, 86, 0, 82, 48, t2);
}
function getCoolColor(temp, unit = "°F") {
  const minTemp = unit === "°C" ? 18 : 65;
  const maxTemp = unit === "°C" ? 28 : 82;
  const t2 = clamp((maxTemp - temp) / (maxTemp - minTemp), 0, 1);
  return interpolateHsl(204, 85, 90, 202, 92, 38, t2);
}
function getHeatTextColor(temp, unit = "°F") {
  const threshold = unit === "°C" ? 18 : 64;
  return temp >= threshold ? "#ffffff" : "#431407";
}
function getCoolTextColor(temp, unit = "°F") {
  const threshold = unit === "°C" ? 22 : 72;
  return temp <= threshold ? "#ffffff" : "#082f49";
}
function getSplitOrientation(width, height) {
  if (height < 38 || width > height) {
    return "side-by-side";
  }
  return "stacked";
}
var __defProp$6 = Object.defineProperty;
var __decorateClass$6 = (decorators, target, key, kind) => {
  var result = void 0;
  for (var i2 = decorators.length - 1, decorator; i2 >= 0; i2--)
    if (decorator = decorators[i2])
      result = decorator(target, key, result) || result;
  if (result) __defProp$6(target, key, result);
  return result;
};
const _PresetDialog = class _PresetDialog extends i {
  constructor() {
    super(...arguments);
    this.temperatureUnit = "°F";
    this.minDeadband = 2;
    this.minTemp = 45;
    this.maxTemp = 85;
    this.currentMode = "heat_cool";
    this.heatTo = 68;
    this.coolTo = 74;
    this.splitMinute = 720;
  }
  connectedCallback() {
    super.connectedCallback();
    if (this.block) {
      this.currentMode = this.block.hvac_mode || "heat_cool";
      this.heatTo = this.block.heat_to ?? 68;
      this.coolTo = this.block.cool_to ?? 74;
      const dur = this.block.endMinutes - this.block.startMinutes;
      this.splitMinute = Math.min(
        this.block.endMinutes - 15,
        Math.max(this.block.startMinutes + 15, Math.round((this.block.startMinutes + dur / 2) / 15) * 15)
      );
    }
  }
  stepSplit(deltaMinutes) {
    const next = this.splitMinute + deltaMinutes;
    if (next <= this.block.startMinutes || next >= this.block.endMinutes) return;
    this.splitMinute = next;
  }
  handleSplit() {
    this.dispatchEvent(
      new CustomEvent("split-block", {
        detail: {
          blockId: this.block.id,
          day: this.block.day,
          splitMinute: this.splitMinute
        },
        bubbles: true,
        composed: true
      })
    );
  }
  handleSetMode(mode) {
    this.currentMode = mode;
  }
  stepHeat(delta) {
    const next = this.heatTo + delta;
    if (next < this.minTemp) return;
    if (this.currentMode === "heat_cool" && next > this.coolTo - this.minDeadband) {
      return;
    }
    this.heatTo = next;
  }
  stepCool(delta) {
    const next = this.coolTo + delta;
    if (next > this.maxTemp) return;
    if (this.currentMode === "heat_cool" && next < this.heatTo + this.minDeadband) {
      return;
    }
    this.coolTo = next;
  }
  handleSave() {
    this.dispatchEvent(
      new CustomEvent("save-block", {
        detail: {
          block: {
            ...this.block,
            hvac_mode: this.currentMode,
            heat_to: this.heatTo,
            cool_to: this.coolTo
          }
        },
        bubbles: true,
        composed: true
      })
    );
  }
  handleDelete() {
    this.dispatchEvent(
      new CustomEvent("delete-block", {
        detail: { blockId: this.block.id, day: this.block.day },
        bubbles: true,
        composed: true
      })
    );
  }
  handleCopyTo(target) {
    this.dispatchEvent(
      new CustomEvent("copy-block-to", {
        detail: {
          block: {
            ...this.block,
            hvac_mode: this.currentMode,
            heat_to: this.heatTo,
            cool_to: this.coolTo
          },
          target
        },
        bubbles: true,
        composed: true
      })
    );
  }
  handleClose() {
    this.dispatchEvent(new CustomEvent("close-dialog", { bubbles: true, composed: true }));
  }
  render() {
    var _a2;
    if (!this.block) return b``;
    const dayName = ((_a2 = DAY_LABELS[this.block.day]) == null ? void 0 : _a2.full) || this.block.day;
    const timeRange = `${formatTimeDisplay(this.block.startMinutes)} – ${formatTimeDisplay(this.block.endMinutes)}`;
    const heatColor = getHeatColor(this.heatTo, this.temperatureUnit);
    const heatText = getHeatTextColor(this.heatTo, this.temperatureUnit);
    const coolColor = getCoolColor(this.coolTo, this.temperatureUnit);
    const coolText = getCoolTextColor(this.coolTo, this.temperatureUnit);
    return b`
      <div class="modal-backdrop" @click=${(e2) => e2.target === e2.currentTarget && this.handleClose()}>
        <div class="dialog-card">
          <div class="dialog-header">
            <div>
              <h3 class="dialog-title">${dayName} Preset</h3>
              <div class="dialog-subtitle">${timeRange}</div>
            </div>
            <button class="close-btn" @click=${this.handleClose}>&times;</button>
          </div>

          <div class="dialog-body">
            <!-- Mode Selector -->
            <div class="mode-selector">
              <button
                class="mode-btn ${this.currentMode === "heat_cool" ? "active" : ""}"
                @click=${() => this.handleSetMode("heat_cool")}
              >
                <span>Dual</span>
                <span>Auto</span>
              </button>
              <button
                class="mode-btn ${this.currentMode === "heat" ? "active" : ""}"
                @click=${() => this.handleSetMode("heat")}
              >
                <span>🔥</span>
                <span>Heat</span>
              </button>
              <button
                class="mode-btn ${this.currentMode === "cool" ? "active" : ""}"
                @click=${() => this.handleSetMode("cool")}
              >
                <span>❄️</span>
                <span>Cool</span>
              </button>
              <button
                class="mode-btn ${this.currentMode === "off" ? "active" : ""}"
                @click=${() => this.handleSetMode("off")}
              >
                <span>⭕</span>
                <span>Off</span>
              </button>
            </div>

            <!-- Setpoint Steppers -->
            <div class="setpoint-section">
              ${this.currentMode === "heat_cool" || this.currentMode === "cool" ? b`
                    <div class="stepper-row">
                      <div class="stepper-label">
                        <div class="stepper-name">
                          <span>❄️</span> Cool To
                        </div>
                      </div>
                      <div class="stepper-controls">
                        <button
                          class="step-btn"
                          @click=${() => this.stepCool(-1)}
                          ?disabled=${this.coolTo <= (this.currentMode === "heat_cool" ? this.heatTo + this.minDeadband : this.minTemp)}
                        >-</button>
                        <div
                          class="stepper-badge"
                          style="background-color: ${coolColor}; color: ${coolText};"
                        >
                          ${this.coolTo}°
                        </div>
                        <button
                          class="step-btn"
                          @click=${() => this.stepCool(1)}
                          ?disabled=${this.coolTo >= this.maxTemp}
                        >+</button>
                      </div>
                    </div>
                  ` : ""}

              ${this.currentMode === "heat_cool" || this.currentMode === "heat" ? b`
                    <div class="stepper-row">
                      <div class="stepper-label">
                        <div class="stepper-name">
                          <span>🔥</span> Heat To
                        </div>
                      </div>
                      <div class="stepper-controls">
                        <button
                          class="step-btn"
                          @click=${() => this.stepHeat(-1)}
                          ?disabled=${this.heatTo <= this.minTemp}
                        >-</button>
                        <div
                          class="stepper-badge"
                          style="background-color: ${heatColor}; color: ${heatText};"
                        >
                          ${this.heatTo}°
                        </div>
                        <button
                          class="step-btn"
                          @click=${() => this.stepHeat(1)}
                          ?disabled=${this.heatTo >= (this.currentMode === "heat_cool" ? this.coolTo - this.minDeadband : this.maxTemp)}
                        >+</button>
                      </div>
                    </div>
                  ` : ""}

              ${this.currentMode === "off" ? b`
                    <div style="text-align: center; color: var(--secondary-text-color, #9ca3af); font-size: 0.9rem; padding: 12px;">
                      Zone will be turned OFF during this time interval.
                    </div>
                  ` : ""}
            </div>

            <!-- Split Section -->
            ${this.block.endMinutes - this.block.startMinutes >= 30 ? b`
                  <div class="split-section">
                    <div class="split-header">✂️ Split Block at Time</div>
                    <div class="split-controls">
                      <button
                        class="step-btn"
                        style="width: 32px; height: 32px; font-size: 1rem;"
                        @click=${() => this.stepSplit(-15)}
                        ?disabled=${this.splitMinute <= this.block.startMinutes + 15}
                      >-</button>
                      <div class="split-badge">${formatTimeDisplay(this.splitMinute)}</div>
                      <button
                        class="step-btn"
                        style="width: 32px; height: 32px; font-size: 1rem;"
                        @click=${() => this.stepSplit(15)}
                        ?disabled=${this.splitMinute >= this.block.endMinutes - 15}
                      >+</button>
                      <button class="split-action-btn" @click=${this.handleSplit}>
                        Split into Two
                      </button>
                    </div>
                  </div>
                ` : ""}

            <!-- Quick Copy Shortcuts -->
            <div style="font-size: 0.8rem; font-weight: 500; color: var(--secondary-text-color, #9ca3af);">
              Quick Copy:
            </div>
            <div class="shortcuts-section">
              <button class="shortcut-btn" @click=${() => this.handleCopyTo("weekdays")}>
                Copy to Weekdays
              </button>
              <button class="shortcut-btn" @click=${() => this.handleCopyTo("weekend")}>
                Copy to Weekend
              </button>
              <button class="shortcut-btn" @click=${() => this.handleCopyTo("all")}>
                Copy to All 7 Days
              </button>
            </div>
          </div>

          <div class="dialog-footer">
            <button class="delete-btn" @click=${this.handleDelete}>Delete Block</button>
            <button class="save-btn" @click=${this.handleSave}>Apply</button>
          </div>
        </div>
      </div>
    `;
  }
};
_PresetDialog.styles = i$3`
    :host {
      display: block;
    }

    .modal-backdrop {
      position: fixed;
      top: 0;
      left: 0;
      right: 0;
      bottom: 0;
      background: rgba(0, 0, 0, 0.65);
      backdrop-filter: blur(4px);
      z-index: 999;
      display: flex;
      align-items: center;
      justify-content: center;
      padding: 16px;
      box-sizing: border-box;
    }

    .dialog-card {
      background: var(--card-background-color, #1f2937);
      color: var(--primary-text-color, #f3f4f6);
      border-radius: 16px;
      border: 1px solid var(--divider-color, rgba(255, 255, 255, 0.1));
      width: 100%;
      max-width: 440px;
      box-shadow: 0 20px 25px -5px rgba(0, 0, 0, 0.5), 0 8px 10px -6px rgba(0, 0, 0, 0.5);
      overflow: hidden;
      animation: popIn 0.18s ease-out;
    }

    @keyframes popIn {
      from {
        opacity: 0;
        transform: scale(0.95);
      }
      to {
        opacity: 1;
        transform: scale(1);
      }
    }

    .dialog-header {
      padding: 16px 20px;
      border-bottom: 1px solid var(--divider-color, rgba(255, 255, 255, 0.08));
      display: flex;
      justify-content: space-between;
      align-items: center;
    }

    .dialog-title {
      font-size: 1.15rem;
      font-weight: 600;
      margin: 0;
    }

    .dialog-subtitle {
      font-size: 0.85rem;
      color: var(--secondary-text-color, #9ca3af);
      margin-top: 2px;
    }

    .close-btn {
      background: transparent;
      border: none;
      color: var(--secondary-text-color, #9ca3af);
      font-size: 1.5rem;
      cursor: pointer;
      line-height: 1;
      padding: 4px;
      border-radius: 6px;
    }
    .close-btn:hover {
      color: #fff;
      background: rgba(255, 255, 255, 0.08);
    }

    .dialog-body {
      padding: 20px;
      display: flex;
      flex-direction: column;
      gap: 20px;
    }

    /* Mode selector */
    .mode-selector {
      display: grid;
      grid-template-columns: repeat(4, 1fr);
      gap: 6px;
      background: rgba(0, 0, 0, 0.25);
      padding: 4px;
      border-radius: 10px;
    }

    .mode-btn {
      padding: 8px 6px;
      font-size: 0.82rem;
      font-weight: 500;
      border-radius: 8px;
      border: none;
      cursor: pointer;
      background: transparent;
      color: var(--secondary-text-color, #9ca3af);
      transition: all 0.15s ease;
      display: flex;
      flex-direction: column;
      align-items: center;
      gap: 4px;
    }

    .mode-btn:hover {
      color: #fff;
    }

    .mode-btn.active {
      background: var(--primary-color, #3b82f6);
      color: #ffffff;
      font-weight: 600;
      box-shadow: 0 2px 4px rgba(0, 0, 0, 0.2);
    }

    /* Temperature controls */
    .setpoint-section {
      display: flex;
      flex-direction: column;
      gap: 14px;
    }

    .stepper-row {
      display: flex;
      align-items: center;
      justify-content: space-between;
      padding: 12px 16px;
      border-radius: 12px;
      background: rgba(255, 255, 255, 0.04);
      border: 1px solid rgba(255, 255, 255, 0.06);
    }

    .stepper-label {
      display: flex;
      flex-direction: column;
      gap: 2px;
    }

    .stepper-name {
      font-size: 0.9rem;
      font-weight: 500;
      display: flex;
      align-items: center;
      gap: 6px;
    }

    .stepper-badge {
      font-size: 1.3rem;
      font-weight: 700;
      padding: 4px 10px;
      border-radius: 8px;
      min-width: 55px;
      text-align: center;
    }

    .stepper-controls {
      display: flex;
      align-items: center;
      gap: 10px;
    }

    .step-btn {
      width: 36px;
      height: 36px;
      border-radius: 50%;
      border: 1px solid rgba(255, 255, 255, 0.15);
      background: rgba(255, 255, 255, 0.08);
      color: #fff;
      font-size: 1.2rem;
      cursor: pointer;
      display: flex;
      align-items: center;
      justify-content: center;
      transition: background 0.15s;
    }
    .step-btn:hover:not(:disabled) {
      background: rgba(255, 255, 255, 0.2);
    }
    .step-btn:disabled {
      opacity: 0.3;
      cursor: not-allowed;
    }

    /* Split block section */
    .split-section {
      display: flex;
      flex-direction: column;
      gap: 8px;
      padding: 12px 14px;
      border-radius: 10px;
      background: rgba(255, 255, 255, 0.03);
      border: 1px dashed rgba(255, 255, 255, 0.12);
    }

    .split-header {
      font-size: 0.82rem;
      font-weight: 500;
      color: var(--secondary-text-color, #9ca3af);
    }

    .split-controls {
      display: flex;
      align-items: center;
      gap: 10px;
    }

    .split-badge {
      font-size: 0.95rem;
      font-weight: 600;
      padding: 4px 10px;
      border-radius: 6px;
      background: rgba(255, 255, 255, 0.08);
      color: #fff;
    }

    .split-action-btn {
      margin-left: auto;
      padding: 6px 12px;
      font-size: 0.8rem;
      font-weight: 600;
      border-radius: 6px;
      border: 1px solid var(--primary-color, #38bdf8);
      background: rgba(56, 189, 248, 0.15);
      color: var(--primary-color, #38bdf8);
      cursor: pointer;
      transition: all 0.15s;
    }
    .split-action-btn:hover {
      background: var(--primary-color, #38bdf8);
      color: #fff;
    }

    /* Copy shortcuts */
    .shortcuts-section {
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
    }

    .shortcut-btn {
      flex: 1;
      min-width: 100px;
      padding: 7px 10px;
      font-size: 0.78rem;
      border-radius: 8px;
      background: rgba(255, 255, 255, 0.05);
      border: 1px solid rgba(255, 255, 255, 0.1);
      color: var(--secondary-text-color, #9ca3af);
      cursor: pointer;
      text-align: center;
      transition: background 0.15s;
    }
    .shortcut-btn:hover {
      background: rgba(255, 255, 255, 0.12);
      color: #fff;
    }

    /* Dialog footer */
    .dialog-footer {
      padding: 16px 20px;
      border-top: 1px solid var(--divider-color, rgba(255, 255, 255, 0.08));
      display: flex;
      justify-content: space-between;
      align-items: center;
      background: rgba(0, 0, 0, 0.15);
    }

    .delete-btn {
      background: transparent;
      border: 1px solid #ef4444;
      color: #ef4444;
      padding: 8px 14px;
      border-radius: 8px;
      font-size: 0.85rem;
      font-weight: 500;
      cursor: pointer;
      transition: all 0.15s;
    }
    .delete-btn:hover {
      background: #ef4444;
      color: #fff;
    }

    .save-btn {
      background: var(--primary-color, #3b82f6);
      border: none;
      color: #fff;
      padding: 9px 20px;
      border-radius: 8px;
      font-size: 0.9rem;
      font-weight: 600;
      cursor: pointer;
      transition: opacity 0.15s;
    }
    .save-btn:hover {
      opacity: 0.9;
    }
  `;
let PresetDialog = _PresetDialog;
__decorateClass$6([
  n2({ type: Object })
], PresetDialog.prototype, "block");
__decorateClass$6([
  n2({ type: String })
], PresetDialog.prototype, "temperatureUnit");
__decorateClass$6([
  n2({ type: Number })
], PresetDialog.prototype, "minDeadband");
__decorateClass$6([
  n2({ type: Number })
], PresetDialog.prototype, "minTemp");
__decorateClass$6([
  n2({ type: Number })
], PresetDialog.prototype, "maxTemp");
__decorateClass$6([
  r()
], PresetDialog.prototype, "currentMode");
__decorateClass$6([
  r()
], PresetDialog.prototype, "heatTo");
__decorateClass$6([
  r()
], PresetDialog.prototype, "coolTo");
__decorateClass$6([
  r()
], PresetDialog.prototype, "splitMinute");
if (!customElements.get("preset-dialog")) {
  customElements.define("preset-dialog", PresetDialog);
}
var __defProp$5 = Object.defineProperty;
var __decorateClass$5 = (decorators, target, key, kind) => {
  var result = void 0;
  for (var i2 = decorators.length - 1, decorator; i2 >= 0; i2--)
    if (decorator = decorators[i2])
      result = decorator(target, key, result) || result;
  if (result) __defProp$5(target, key, result);
  return result;
};
const _SchedulePresetCardEditor = class _SchedulePresetCardEditor extends i {
  setConfig(config) {
    this._config = {
      step_size: 15,
      temperature_unit: "°F",
      min_deadband: 2,
      ...config,
      type: "custom:schedule-preset-card"
    };
  }
  _valueChanged(key, value) {
    if (!this._config) return;
    this._config = {
      ...this._config,
      [key]: value
    };
    this.dispatchEvent(
      new CustomEvent("config-changed", {
        detail: { config: this._config },
        bubbles: true,
        composed: true
      })
    );
  }
  render() {
    var _a2;
    if (!this._config) return b``;
    const scheduleEntities = Object.keys(((_a2 = this.hass) == null ? void 0 : _a2.states) || {}).filter((entityId) => {
      var _a3, _b;
      if (!entityId.startsWith("schedule.")) return false;
      const stateObj = (_a3 = this.hass) == null ? void 0 : _a3.states[entityId];
      return ((_b = stateObj == null ? void 0 : stateObj.attributes) == null ? void 0 : _b.editable) !== false;
    }).sort();
    return b`
      <div class="editor-container">
        <!-- Target Schedule Entity -->
        <div class="form-row">
          <label class="form-label">Default Schedule Entity (optional)</label>
          <select
            class="form-select"
            .value=${this._config.entity || ""}
            @change=${(e2) => this._valueChanged("entity", e2.target.value)}
          >
            <option value="">(All schedules selectable in card)</option>
            ${scheduleEntities.map((id) => {
      var _a3, _b, _c;
      const friendlyName = ((_c = (_b = (_a3 = this.hass) == null ? void 0 : _a3.states[id]) == null ? void 0 : _b.attributes) == null ? void 0 : _c.friendly_name) || id;
      return b`
                <option value=${id} ?selected=${this._config.entity === id}>
                  ${friendlyName} (${id})
                </option>
              `;
    })}
          </select>
          <span style="font-size: 0.75rem; color: var(--secondary-text-color, #9ca3af);">
            Note: Only UI-created schedules are shown. YAML-defined schedules are static and not editable via GUI.
          </span>
        </div>

        <!-- Card Title -->
        <div class="form-row">
          <label class="form-label">Card Title (optional)</label>
          <input
            type="text"
            class="form-input"
            placeholder="e.g. First Floor Climate Schedule"
            .value=${this._config.title || ""}
            @input=${(e2) => this._valueChanged("title", e2.target.value)}
          />
        </div>

        <!-- Settings Grid -->
        <div class="form-grid">
          <!-- Temperature Unit -->
          <div class="form-row">
            <label class="form-label">Temperature Unit</label>
            <div class="unit-selector">
              <button
                type="button"
                class="unit-btn ${this._config.temperature_unit !== "°C" ? "active" : ""}"
                @click=${() => this._valueChanged("temperature_unit", "°F")}
              >°F</button>
              <button
                type="button"
                class="unit-btn ${this._config.temperature_unit === "°C" ? "active" : ""}"
                @click=${() => this._valueChanged("temperature_unit", "°C")}
              >°C</button>
            </div>
          </div>

          <!-- Time Step Size -->
          <div class="form-row">
            <label class="form-label">Snapping Interval</label>
            <select
              class="form-select"
              .value=${String(this._config.step_size || 15)}
              @change=${(e2) => this._valueChanged("step_size", parseInt(e2.target.value, 10))}
            >
              <option value="15" ?selected=${(this._config.step_size || 15) === 15}>15 Minutes</option>
              <option value="30" ?selected=${this._config.step_size === 30}>30 Minutes</option>
              <option value="60" ?selected=${this._config.step_size === 60}>60 Minutes</option>
            </select>
          </div>
        </div>

        <!-- Minimum Deadband -->
        <div class="form-row">
          <label class="form-label">Min Deadband Between Heat & Cool</label>
          <input
            type="number"
            class="form-input"
            min="0"
            max="15"
            step="1"
            .value=${String(this._config.min_deadband ?? 2)}
            @input=${(e2) => this._valueChanged("min_deadband", parseFloat(e2.target.value) || 0)}
          />
        </div>
      </div>
    `;
  }
};
_SchedulePresetCardEditor.styles = i$3`
    :host {
      display: block;
      font-family: var(--paper-font-body1_-_font-family, Roboto, sans-serif);
      color: var(--primary-text-color, #e1e7ec);
    }

    .editor-container {
      display: flex;
      flex-direction: column;
      gap: 16px;
      padding: 12px 4px;
    }

    .form-row {
      display: flex;
      flex-direction: column;
      gap: 6px;
    }

    .form-label {
      font-size: 0.88rem;
      font-weight: 500;
      color: var(--secondary-text-color, #9ca3af);
    }

    .form-input,
    .form-select {
      background: var(--input-idle-line-color, rgba(255, 255, 255, 0.08));
      color: var(--primary-text-color, #ffffff);
      border: 1px solid var(--divider-color, rgba(255, 255, 255, 0.15));
      border-radius: 8px;
      padding: 10px 12px;
      font-size: 0.92rem;
      box-sizing: border-box;
      width: 100%;
      outline: none;
      transition: border-color 0.15s;
    }

    .form-input:focus,
    .form-select:focus {
      border-color: var(--primary-color, #38bdf8);
    }

    .form-select {
      color-scheme: dark;
    }
    .form-select optgroup {
      background: var(--card-background-color, var(--ha-card-background, #1e293b));
      color: var(--secondary-text-color, #9ca3af);
    }
    .form-select option {
      background: var(--card-background-color, var(--ha-card-background, #1e293b));
      color: var(--primary-text-color, #ffffff);
    }

    .form-grid {
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 14px;
    }

    .unit-selector {
      display: flex;
      border-radius: 8px;
      overflow: hidden;
      border: 1px solid var(--divider-color, rgba(255, 255, 255, 0.15));
    }

    .unit-btn {
      flex: 1;
      padding: 8px 12px;
      background: rgba(255, 255, 255, 0.05);
      border: none;
      color: var(--secondary-text-color, #9ca3af);
      cursor: pointer;
      font-weight: 600;
      font-size: 0.9rem;
      transition: all 0.15s;
    }

    .unit-btn.active {
      background: var(--primary-color, #38bdf8);
      color: #0f172a;
    }
  `;
let SchedulePresetCardEditor = _SchedulePresetCardEditor;
__decorateClass$5([
  n2({ attribute: false })
], SchedulePresetCardEditor.prototype, "hass");
__decorateClass$5([
  r()
], SchedulePresetCardEditor.prototype, "_config");
if (!customElements.get("schedule-preset-card-editor")) {
  customElements.define("schedule-preset-card-editor", SchedulePresetCardEditor);
}
var __defProp$4 = Object.defineProperty;
var __decorateClass$4 = (decorators, target, key, kind) => {
  var result = void 0;
  for (var i2 = decorators.length - 1, decorator; i2 >= 0; i2--)
    if (decorator = decorators[i2])
      result = decorator(target, key, result) || result;
  if (result) __defProp$4(target, key, result);
  return result;
};
const _SchedulePresetCard = class _SchedulePresetCard extends i {
  constructor() {
    super(...arguments);
    this.schedules = [];
    this.selectedScheduleId = "";
    this.blocksByDay = {
      monday: [],
      tuesday: [],
      wednesday: [],
      thursday: [],
      friday: [],
      saturday: [],
      sunday: []
    };
    this.activeEditingBlock = null;
    this.isSaving = false;
    this.isYamlSchedule = false;
    this.isCompact = typeof window !== "undefined" && window.matchMedia ? window.matchMedia("(max-width: 768px)").matches || window.matchMedia("(pointer: coarse) and (max-width: 1024px)").matches : false;
    this.isEditMode = false;
    this.isForeign = false;
    this.dragAction = null;
    this.lastDragEndTime = 0;
    this._lastLoadedScheduleHash = "";
    this._lastScheduleStatesSig = "";
    this._hasInitialSync = false;
  }
  setConfig(config) {
    if (!config) {
      throw new Error("Invalid configuration");
    }
    this.config = {
      step_size: 15,
      temperature_unit: "°F",
      min_deadband: 2,
      min_temp: 45,
      max_temp: 85,
      ...config
    };
  }
  getCardSize() {
    return this.isCompact ? 5 : 10;
  }
  static async getConfigElement() {
    return document.createElement("schedule-preset-card-editor");
  }
  static getStubConfig() {
    return {
      type: "custom:schedule-preset-card",
      title: "Climate Schedule",
      temperature_unit: "°F",
      step_size: 15,
      min_deadband: 2
    };
  }
  connectedCallback() {
    var _a2;
    super.connectedCallback();
    try {
      const savedCompact = localStorage.getItem("schedule-preset-card-compact");
      if (savedCompact !== null) {
        this.isCompact = savedCompact === "true";
      } else if (((_a2 = this.config) == null ? void 0 : _a2.compact) !== void 0) {
        this.isCompact = Boolean(this.config.compact);
      } else if (typeof window !== "undefined" && window.matchMedia) {
        this.isCompact = window.matchMedia("(max-width: 768px)").matches || window.matchMedia("(pointer: coarse) and (max-width: 1024px)").matches;
      }
    } catch {
    }
    this._unsubscribeSync = subscribeScheduleUpdates((scheduleId) => {
      this.syncFromHass(true);
    });
  }
  disconnectedCallback() {
    super.disconnectedCallback();
    if (this._unsubscribeSync) {
      this._unsubscribeSync();
      this._unsubscribeSync = void 0;
    }
    if (this._heartbeatTimer) {
      clearInterval(this._heartbeatTimer);
      this._heartbeatTimer = void 0;
    }
    if (this.isEditMode) {
      this.sendLockSignal(false);
    }
  }
  sendLockSignal(acquire) {
    var _a2, _b;
    if (!this.hass || !this.selectedScheduleId) return;
    const action = acquire ? "acquire_schedule_lock" : "release_schedule_lock";
    if (!((_b = (_a2 = this.hass.services) == null ? void 0 : _a2.hvac_fusion) == null ? void 0 : _b[action])) return;
    this.hass.callService("hvac_fusion", action, {
      schedule_id: this.selectedScheduleId,
      ...acquire ? { duration: 300 } : {}
    });
  }
  toggleEditMode() {
    if (this.isYamlSchedule || this.isForeign) return;
    this.isEditMode = !this.isEditMode;
    if (this.isEditMode) {
      this.sendLockSignal(true);
      if (this._heartbeatTimer) clearInterval(this._heartbeatTimer);
      this._heartbeatTimer = setInterval(() => {
        if (this.isEditMode) this.sendLockSignal(true);
      }, 6e4);
    } else {
      if (this._heartbeatTimer) {
        clearInterval(this._heartbeatTimer);
        this._heartbeatTimer = void 0;
      }
      this.sendLockSignal(false);
    }
  }
  toggleCompact() {
    this.isCompact = !this.isCompact;
    try {
      localStorage.setItem("schedule-preset-card-compact", String(this.isCompact));
    } catch {
    }
  }
  willUpdate(changedProps) {
    if (changedProps.has("hass") && this.hass) {
      const sig = Object.entries(this.hass.states).filter(([id]) => id.startsWith("schedule.")).map(([id, st]) => `${id}:${(st == null ? void 0 : st.last_updated) || ""}`).join("|");
      if (!this._hasInitialSync || sig !== this._lastScheduleStatesSig) {
        this._hasInitialSync = true;
        this._lastScheduleStatesSig = sig;
        this.syncFromHass();
      }
    }
  }
  async syncFromHass(forceReload = false) {
    if (!this.hass || this.isSaving || this.dragAction || this.activeEditingBlock) return;
    const list = await fetchScheduleList(this.hass);
    this.schedules = list;
    let targetId = null;
    try {
      targetId = localStorage.getItem("schedule-preset-card-selected");
    } catch {
    }
    if (!targetId || !list.some((s2) => s2.id === targetId)) {
      if (this.config.entity) {
        const found = await findScheduleInList(list, this.config.entity, this.hass);
        if (found) {
          targetId = found.id;
        } else {
          targetId = this.config.entity.replace(/^schedule\./, "");
        }
      }
    }
    if ((!targetId || !list.some((s2) => s2.id === targetId)) && list.length > 0) {
      targetId = list[0].id;
    }
    if (targetId) {
      const item = list.find((s2) => s2.id === targetId);
      const itemHash = item ? JSON.stringify(item) : "";
      if (forceReload || targetId !== this.selectedScheduleId || itemHash && itemHash !== this._lastLoadedScheduleHash) {
        this.selectedScheduleId = targetId;
        this._lastLoadedScheduleHash = itemHash;
        this.loadScheduleBlocks(targetId);
      }
    }
  }
  loadScheduleBlocks(scheduleId) {
    const item = this.schedules.find((s2) => s2.id === scheduleId);
    if (item) {
      this._lastLoadedScheduleHash = JSON.stringify(item);
      this.blocksByDay = convertToInternalBlocks(item);
      this.isYamlSchedule = false;
      this.isForeign = isForeignSchedule(item);
      if (this.isForeign && this.isEditMode) {
        this.isEditMode = false;
        this.sendLockSignal(false);
      }
    } else {
      this.isYamlSchedule = true;
      this.isForeign = false;
    }
  }
  handleScheduleSelected(e2) {
    const select = e2.target;
    if (this.isEditMode) {
      this.sendLockSignal(false);
    }
    this.selectedScheduleId = select.value;
    try {
      localStorage.setItem("schedule-preset-card-selected", select.value);
    } catch {
    }
    if (this.isEditMode) {
      this.sendLockSignal(true);
    }
    this.loadScheduleBlocks(select.value);
  }
  // --- Interaction: Dragging, Resizing, and Creating Blocks ---
  handleTrackPointerDown(e2, day) {
    if (this.isYamlSchedule || !this.isEditMode) return;
    const track = e2.currentTarget;
    const rect = track.getBoundingClientRect();
    const clickY = e2.clientY - rect.top;
    const ratio = Math.max(0, Math.min(1, clickY / rect.height));
    const stepSize = this.config.step_size || 15;
    const clickedMinute = snapMinutes(ratio * 1440, stepSize);
    track.setPointerCapture(e2.pointerId);
    this.dragAction = {
      type: "create",
      day,
      initialY: e2.clientY,
      initialMinute: clickedMinute,
      currentMinute: clickedMinute,
      hasDragged: false
    };
  }
  handleBlockClick(e2, block) {
    var _a2;
    e2.stopPropagation();
    if (this.isYamlSchedule || !this.isEditMode) return;
    if (Date.now() - this.lastDragEndTime < 350 || ((_a2 = this.dragAction) == null ? void 0 : _a2.hasDragged)) return;
    this.activeEditingBlock = block;
  }
  handleResizePointerDown(e2, block, type) {
    if (this.isYamlSchedule || !this.isEditMode) return;
    e2.stopPropagation();
    e2.target.setPointerCapture(e2.pointerId);
    const blockList = this.blocksByDay[block.day];
    let abuttingBlockId;
    if (type === "resize-end") {
      const neighbor = blockList.find((b2) => b2.id !== block.id && b2.startMinutes === block.endMinutes);
      if (neighbor) abuttingBlockId = neighbor.id;
    } else if (type === "resize-start") {
      const neighbor = blockList.find((b2) => b2.id !== block.id && b2.endMinutes === block.startMinutes);
      if (neighbor) abuttingBlockId = neighbor.id;
    }
    this.dragAction = {
      type,
      blockId: block.id,
      abuttingBlockId,
      day: block.day,
      initialY: e2.clientY,
      initialMinute: type === "resize-start" ? block.startMinutes : block.endMinutes,
      currentMinute: type === "resize-start" ? block.startMinutes : block.endMinutes,
      initialStart: block.startMinutes,
      initialEnd: block.endMinutes,
      hasDragged: false
    };
  }
  handleTrackPointerMove(e2, day) {
    if (!this.dragAction || this.dragAction.day !== day) return;
    if (Math.abs(e2.clientY - this.dragAction.initialY) > 5) {
      this.dragAction.hasDragged = true;
    }
    const track = e2.currentTarget;
    const rect = track.getBoundingClientRect();
    const currentY = e2.clientY - rect.top;
    const ratio = Math.max(0, Math.min(1, currentY / rect.height));
    const stepSize = this.config.step_size || 15;
    const currentMinute = snapMinutes(ratio * 1440, stepSize);
    const { type, blockId, abuttingBlockId, initialMinute } = this.dragAction;
    const blockList = this.blocksByDay[day];
    if (type === "create") {
      if (!this.dragAction.hasDragged) return;
      this.dragAction.currentMinute = currentMinute;
      this.requestUpdate();
      return;
    }
    const currentBlock = blockList.find((b2) => b2.id === blockId);
    if (!currentBlock) return;
    if (type === "resize-start") {
      const nextStart = Math.min(currentBlock.endMinutes - stepSize, Math.max(0, currentMinute));
      this.dragAction.currentMinute = nextStart;
      if (nextStart !== currentBlock.startMinutes) {
        currentBlock.startMinutes = nextStart;
        if (abuttingBlockId) {
          const neighbor = blockList.find((b2) => b2.id === abuttingBlockId);
          if (neighbor) {
            neighbor.endMinutes = nextStart;
          }
        }
      }
      this.requestUpdate();
    } else if (type === "resize-end") {
      const nextEnd = Math.max(currentBlock.startMinutes + stepSize, Math.min(1440, currentMinute));
      this.dragAction.currentMinute = nextEnd;
      if (nextEnd !== currentBlock.endMinutes) {
        currentBlock.endMinutes = nextEnd;
        if (abuttingBlockId) {
          const neighbor = blockList.find((b2) => b2.id === abuttingBlockId);
          if (neighbor) {
            neighbor.startMinutes = nextEnd;
          }
        }
      }
      this.requestUpdate();
    }
  }
  handleTrackPointerUp() {
    if (!this.dragAction) return;
    const { type, day, initialMinute, hasDragged } = this.dragAction;
    if (type === "create") {
      if (!hasDragged) {
        const existing = this.blocksByDay[day].find(
          (b2) => initialMinute >= b2.startMinutes && initialMinute < b2.endMinutes
        );
        if (existing) {
          this.activeEditingBlock = existing;
        } else {
          this.config.step_size || 15;
          const newStart = initialMinute;
          const newEnd = Math.min(1440, newStart + 60);
          const newBlock = {
            id: `${day}_block_${Date.now()}`,
            day,
            startMinutes: newStart,
            endMinutes: newEnd,
            hvac_mode: "heat_cool",
            heat_to: 68,
            cool_to: 74
          };
          this.blocksByDay = {
            ...this.blocksByDay,
            [day]: [...this.blocksByDay[day], newBlock].sort((a2, b2) => a2.startMinutes - b2.startMinutes)
          };
          this.activeEditingBlock = newBlock;
        }
      } else {
        const stepSize = this.config.step_size || 15;
        const curMin = this.dragAction.currentMinute ?? initialMinute;
        const start = Math.min(initialMinute, curMin);
        const end = Math.max(start + stepSize, Math.max(initialMinute, curMin));
        this.carveAndInsertBlock(day, start, Math.min(1440, end));
      }
    }
    if (hasDragged) {
      this.lastDragEndTime = Date.now();
    }
    this.dragAction = null;
    this.saveCurrentSchedule();
  }
  carveAndInsertBlock(day, carveStart, carveEnd) {
    const blockList = this.blocksByDay[day];
    const nextBlocks = [];
    const intersected = blockList.find(
      (b2) => b2.startMinutes < carveEnd && b2.endMinutes > carveStart
    );
    for (const b2 of blockList) {
      if (b2.endMinutes <= carveStart || b2.startMinutes >= carveEnd) {
        nextBlocks.push(b2);
      } else if (b2.startMinutes < carveStart && b2.endMinutes > carveEnd) {
        nextBlocks.push({
          ...b2,
          id: `${b2.day}_block_${Date.now()}_left`,
          endMinutes: carveStart
        });
        nextBlocks.push({
          ...b2,
          id: `${b2.day}_block_${Date.now()}_right`,
          startMinutes: carveEnd
        });
      } else if (b2.startMinutes < carveStart && b2.endMinutes > carveStart && b2.endMinutes <= carveEnd) {
        nextBlocks.push({
          ...b2,
          endMinutes: carveStart
        });
      } else if (b2.startMinutes >= carveStart && b2.startMinutes < carveEnd && b2.endMinutes > carveEnd) {
        nextBlocks.push({
          ...b2,
          startMinutes: carveEnd
        });
      }
    }
    const newBlock = {
      id: `${day}_block_${Date.now()}`,
      day,
      startMinutes: carveStart,
      endMinutes: carveEnd,
      hvac_mode: (intersected == null ? void 0 : intersected.hvac_mode) || "heat_cool",
      heat_to: (intersected == null ? void 0 : intersected.heat_to) ?? 68,
      cool_to: (intersected == null ? void 0 : intersected.cool_to) ?? 74
    };
    nextBlocks.push(newBlock);
    nextBlocks.sort((a2, b2) => a2.startMinutes - b2.startMinutes);
    this.blocksByDay = {
      ...this.blocksByDay,
      [day]: nextBlocks
    };
  }
  handleSplitBlock(e2) {
    const { blockId, day, splitMinute } = e2.detail;
    const blockList = this.blocksByDay[day];
    const index = blockList.findIndex((b2) => b2.id === blockId);
    if (index === -1) return;
    const original = blockList[index];
    const originalEnd = original.endMinutes;
    original.endMinutes = splitMinute;
    const secondPiece = {
      ...original,
      id: `${day}_block_${Date.now()}`,
      startMinutes: splitMinute,
      endMinutes: originalEnd
    };
    const nextList = [...blockList, secondPiece].sort((a2, b2) => a2.startMinutes - b2.startMinutes);
    this.blocksByDay = {
      ...this.blocksByDay,
      [day]: nextList
    };
    this.activeEditingBlock = null;
    this.saveCurrentSchedule();
  }
  // --- Block Dialog Event Handlers ---
  handleSaveBlock(e2) {
    const updated = e2.detail.block;
    const day = updated.day;
    const list = this.blocksByDay[day].map((b2) => b2.id === updated.id ? updated : b2);
    this.blocksByDay = {
      ...this.blocksByDay,
      [day]: list
    };
    this.activeEditingBlock = null;
    this.saveCurrentSchedule();
  }
  handleDeleteBlock(e2) {
    const { blockId, day } = e2.detail;
    this.blocksByDay = {
      ...this.blocksByDay,
      [day]: this.blocksByDay[day].filter((b2) => b2.id !== blockId)
    };
    this.activeEditingBlock = null;
    this.saveCurrentSchedule();
  }
  handleCopyBlockTo(e2) {
    const { block, target } = e2.detail;
    const targetDays = target === "weekdays" ? ["monday", "tuesday", "wednesday", "thursday", "friday"] : target === "weekend" ? ["saturday", "sunday"] : DAYS_OF_WEEK;
    const nextBlocks = { ...this.blocksByDay };
    for (const day of targetDays) {
      const copy = {
        ...block,
        id: `${day}_block_${Date.now()}_${Math.random()}`,
        day
      };
      nextBlocks[day] = [
        ...nextBlocks[day].filter(
          (b2) => !(b2.startMinutes < copy.endMinutes && b2.endMinutes > copy.startMinutes)
        ),
        copy
      ].sort((a2, b2) => a2.startMinutes - b2.startMinutes);
    }
    this.blocksByDay = nextBlocks;
    this.activeEditingBlock = null;
    this.saveCurrentSchedule();
  }
  async saveCurrentSchedule() {
    if (this.isYamlSchedule || !this.hass || !this.selectedScheduleId) return;
    this.isSaving = true;
    try {
      const schedule = this.schedules.find((s2) => s2.id === this.selectedScheduleId);
      const name = (schedule == null ? void 0 : schedule.name) || this.selectedScheduleId;
      const icon = schedule == null ? void 0 : schedule.icon;
      const haDays = convertToHABlocks(this.blocksByDay);
      await updateHASchedule(this.hass, this.selectedScheduleId, name, haDays, icon);
      this._lastLoadedScheduleHash = JSON.stringify({ ...schedule, ...haDays, name, icon });
    } catch (err) {
      console.error("[schedule-preset-card] Failed to save schedule update:", err);
    } finally {
      this.isSaving = false;
    }
  }
  // --- Rendering ---
  renderGridLines() {
    const step = this.isCompact ? 4 : 2;
    const lines = [];
    for (let hour = step; hour < 24; hour += step) {
      const topPct = hour / 24 * 100;
      lines.push(
        b`<div class="grid-line" style="top: ${topPct}%;"></div>`
      );
    }
    return lines;
  }
  renderBlockCell(block) {
    const trackHeightPx = this.isCompact ? 348 : 548;
    const startPct = block.startMinutes / 1440 * 100;
    const duration = block.endMinutes - block.startMinutes;
    const heightPct = duration / 1440 * 100;
    const heightPx = duration / 1440 * trackHeightPx;
    const unit = this.config.temperature_unit || "°F";
    const heatColor = getHeatColor(block.heat_to, unit);
    const coolColor = getCoolColor(block.cool_to, unit);
    const heatText = getHeatTextColor(block.heat_to, unit);
    const coolText = getCoolTextColor(block.cool_to, unit);
    const tooltip = block.hvac_mode === "heat_cool" ? `Dual: Heat ${block.heat_to}°, Cool ${block.cool_to}° (${formatTimeDisplay(block.startMinutes)} – ${formatTimeDisplay(block.endMinutes)})` : block.hvac_mode === "heat" ? `Heat: ${block.heat_to}° (${formatTimeDisplay(block.startMinutes)} – ${formatTimeDisplay(block.endMinutes)})` : block.hvac_mode === "cool" ? `Cool: ${block.cool_to}° (${formatTimeDisplay(block.startMinutes)} – ${formatTimeDisplay(block.endMinutes)})` : `Off (${formatTimeDisplay(block.startMinutes)} – ${formatTimeDisplay(block.endMinutes)})`;
    const estimatedWidthPx = 60;
    const orientation = getSplitOrientation(estimatedWidthPx, heightPx);
    if (block.isGeneric) {
      const genericTooltip = `Non-Climate Block: No HVAC targets (${formatTimeDisplay(block.startMinutes)} – ${formatTimeDisplay(block.endMinutes)})`;
      return b`
        <div
          class="schedule-cell cell-generic"
          style="top: ${startPct}%; height: ${heightPct}%;"
          title=${genericTooltip}
          @click=${(e2) => this.handleBlockClick(e2, block)}
        >
          <div class="generic-cell-content">
            ${heightPx >= 28 ? "No HVAC" : ""}
          </div>
          <div
            class="resize-handle top"
            @click=${(e2) => e2.stopPropagation()}
            @pointerdown=${(e2) => this.handleResizePointerDown(e2, block, "resize-start")}
          ></div>
          <div
            class="resize-handle bottom"
            @click=${(e2) => e2.stopPropagation()}
            @pointerdown=${(e2) => this.handleResizePointerDown(e2, block, "resize-end")}
          ></div>
        </div>
      `;
    }
    if (block.hvac_mode === "off") {
      return b`
        <div
          class="schedule-cell cell-off"
          style="top: ${startPct}%; height: ${heightPct}%;"
          title=${tooltip}
          @click=${(e2) => this.handleBlockClick(e2, block)}
        >
          ${heightPx >= 28 ? "Off" : ""}
          <div
            class="resize-handle top"
            @click=${(e2) => e2.stopPropagation()}
            @pointerdown=${(e2) => this.handleResizePointerDown(e2, block, "resize-start")}
          ></div>
          <div
            class="resize-handle bottom"
            @click=${(e2) => e2.stopPropagation()}
            @pointerdown=${(e2) => this.handleResizePointerDown(e2, block, "resize-end")}
          ></div>
        </div>
      `;
    }
    if (block.hvac_mode === "heat") {
      return b`
        <div
          class="schedule-cell"
          style="top: ${startPct}%; height: ${heightPct}%; background-color: ${heatColor}; color: ${heatText};"
          title=${tooltip}
          @click=${(e2) => this.handleBlockClick(e2, block)}
        >
          <div style="flex: 1; display: flex; align-items: center; justify-content: center; font-weight: 700; font-size: 0.78rem;">
            ${heightPx >= 20 ? `${block.heat_to}°` : ""}
          </div>
          <div
            class="resize-handle top"
            @click=${(e2) => e2.stopPropagation()}
            @pointerdown=${(e2) => this.handleResizePointerDown(e2, block, "resize-start")}
          ></div>
          <div
            class="resize-handle bottom"
            @click=${(e2) => e2.stopPropagation()}
            @pointerdown=${(e2) => this.handleResizePointerDown(e2, block, "resize-end")}
          ></div>
        </div>
      `;
    }
    if (block.hvac_mode === "cool") {
      return b`
        <div
          class="schedule-cell"
          style="top: ${startPct}%; height: ${heightPct}%; background-color: ${coolColor}; color: ${coolText};"
          title=${tooltip}
          @click=${(e2) => this.handleBlockClick(e2, block)}
        >
          <div style="flex: 1; display: flex; align-items: center; justify-content: center; font-weight: 700; font-size: 0.78rem;">
            ${heightPx >= 20 ? `${block.cool_to}°` : ""}
          </div>
          <div
            class="resize-handle top"
            @click=${(e2) => e2.stopPropagation()}
            @pointerdown=${(e2) => this.handleResizePointerDown(e2, block, "resize-start")}
          ></div>
          <div
            class="resize-handle bottom"
            @click=${(e2) => e2.stopPropagation()}
            @pointerdown=${(e2) => this.handleResizePointerDown(e2, block, "resize-end")}
          ></div>
        </div>
      `;
    }
    const isStacked = orientation === "stacked";
    return b`
      <div
        class="schedule-cell ${isStacked ? "stacked" : "side-by-side"}"
        style="top: ${startPct}%; height: ${heightPct}%;"
        title=${tooltip}
        @click=${(e2) => this.handleBlockClick(e2, block)}
      >
        ${isStacked ? b`
              <!-- Top band: Cooling -->
              <div class="cool-band" style="background-color: ${coolColor}; color: ${coolText};">
                ${heightPx >= 48 ? `${block.cool_to}°` : ""}
              </div>
              <!-- Bottom band: Heating -->
              <div class="heat-band" style="background-color: ${heatColor}; color: ${heatText};">
                ${heightPx >= 48 ? `${block.heat_to}°` : ""}
              </div>
            ` : b`
              <!-- Rotated Side-by-side for short duration blocks -->
              <!-- Left band: Heating -->
              <div class="heat-band" style="background-color: ${heatColor}; color: ${heatText};">
                ${heightPx >= 16 ? `${block.heat_to}°` : ""}
              </div>
              <!-- Right band: Cooling -->
              <div class="cool-band" style="background-color: ${coolColor}; color: ${coolText};">
                ${heightPx >= 16 ? `${block.cool_to}°` : ""}
              </div>
            `}

        <div
          class="resize-handle top"
          @pointerdown=${(e2) => this.handleResizePointerDown(e2, block, "resize-start")}
        ></div>
        <div
          class="resize-handle bottom"
          @pointerdown=${(e2) => this.handleResizePointerDown(e2, block, "resize-end")}
        ></div>
      </div>
    `;
  }
  render() {
    var _a2, _b;
    const title = ((_a2 = this.config) == null ? void 0 : _a2.title) || "Climate Schedule";
    const currentScheduleName = ((_b = this.schedules.find((s2) => s2.id === this.selectedScheduleId)) == null ? void 0 : _b.name) || this.selectedScheduleId || "Schedule";
    const todayIndex = ((/* @__PURE__ */ new Date()).getDay() + 6) % 7;
    const todayKey = DAYS_OF_WEEK[todayIndex];
    return b`
      <ha-card>
        <!-- Header -->
        <div class="card-header-row">
          <div class="title-row">
            <h2 class="card-title" title="${title}">${title}</h2>
            ${this.isYamlSchedule ? b`<span class="yaml-badge" title="Defined in YAML: edits must be made in configuration.yaml">YAML (Read Only)</span>` : this.isForeign ? b`<span class="yaml-badge" title="Non-HVAC schedule data payloads cannot be edited in this card">Non-HVAC (Read Only)</span>` : ""}
          </div>

          <div class="header-actions">
            ${this.schedules.length > 0 ? b`
                  <select class="schedule-select" @change=${this.handleScheduleSelected}>
                    ${(() => {
      const climateSchedules = this.schedules.filter((s2) => !isForeignSchedule(s2));
      const foreignSchedules = this.schedules.filter((s2) => isForeignSchedule(s2));
      if (foreignSchedules.length > 0 && climateSchedules.length > 0) {
        return b`
                          <optgroup label="Climate Schedules">
                            ${climateSchedules.map(
          (s2) => b`
                                <option value=${s2.id} ?selected=${s2.id === this.selectedScheduleId}>
                                  ${s2.name || s2.id}
                                </option>
                              `
        )}
                          </optgroup>
                          <optgroup label="Other Schedules">
                            ${foreignSchedules.map(
          (s2) => b`
                                <option value=${s2.id} ?selected=${s2.id === this.selectedScheduleId}>
                                  ${s2.name || s2.id} (non-HVAC)
                                </option>
                              `
        )}
                          </optgroup>
                        `;
      }
      return this.schedules.map(
        (s2) => b`
                          <option value=${s2.id} ?selected=${s2.id === this.selectedScheduleId}>
                            ${s2.name || s2.id}${isForeignSchedule(s2) ? " (non-HVAC)" : ""}
                          </option>
                        `
      );
    })()}
                  </select>
                ` : b`<span style="font-size: 0.85rem; color: var(--secondary-text-color, #a1a1aa);">${currentScheduleName}</span>`}

            <!-- Edit mode toggle -->
            <button
              class="edit-toggle-btn ${this.isEditMode ? "active" : ""}"
              @click=${this.toggleEditMode}
              ?disabled=${this.isYamlSchedule || this.isForeign}
              title=${this.isYamlSchedule ? "YAML schedules are read-only" : this.isForeign ? "Non-HVAC schedules are read-only" : this.isEditMode ? "Finish editing" : "Enable editing"}
            >
              ${this.isEditMode ? "✓ Done" : "✎ Edit"}
            </button>
          </div>
        </div>

        <!-- 7-Day Timeline Grid -->
        <div class="timeline-container ${this.isCompact ? "compact" : ""} ${this.isEditMode ? "editing" : ""}">
          <!-- Time Axis -->
          <div class="time-axis">
            ${(this.isCompact ? [0, 4, 8, 12, 16, 20, 24] : [0, 2, 4, 6, 8, 10, 12, 14, 16, 18, 20, 22, 24]).map((hour) => {
      return b`
                <div class="time-tick" style="top: calc(32px + (100% - 32px) * ${hour / 24});">
                  ${String(hour).padStart(2, "0")}:00
                </div>
              `;
    })}
          </div>

          <!-- Day Columns -->
          <div class="days-container">
            ${DAYS_OF_WEEK.map((day) => {
      const blocks = this.blocksByDay[day] || [];
      const isToday = day === todayKey;
      return b`
                <div class="day-column">
                  <div class="day-header ${isToday ? "today" : ""}">
                    ${DAY_LABELS[day].short}
                  </div>

                  <div
                    class="day-track"
                    @pointerdown=${(e2) => this.handleTrackPointerDown(e2, day)}
                    @pointermove=${(e2) => this.handleTrackPointerMove(e2, day)}
                    @pointerup=${this.handleTrackPointerUp}
                  >
                    ${this.renderGridLines()}
                    ${blocks.map((block) => this.renderBlockCell(block))}
                    ${this.dragAction && this.dragAction.day === day && this.dragAction.type === "create" && this.dragAction.hasDragged ? (() => {
        const step = this.config.step_size || 15;
        const cur = this.dragAction.currentMinute ?? this.dragAction.initialMinute;
        const start = Math.min(this.dragAction.initialMinute, cur);
        const end = Math.min(1440, Math.max(start + step, Math.max(this.dragAction.initialMinute, cur)));
        const topPct = start / 1440 * 100;
        const heightPct = (end - start) / 1440 * 100;
        return b`
                            <div class="carve-preview" style="top: ${topPct}%; height: ${heightPct}%;">
                              <span class="carve-preview-label">${formatTimeDisplay(start)} – ${formatTimeDisplay(end)}</span>
                            </div>
                          `;
      })() : ""}
                    ${this.dragAction && this.dragAction.day === day && (this.dragAction.type === "resize-start" || this.dragAction.type === "resize-end") && this.dragAction.currentMinute !== void 0 ? (() => {
        const topPct = this.dragAction.currentMinute / 1440 * 100;
        return b`
                            <div class="drag-time-indicator" style="top: ${topPct}%;">
                              <div class="drag-time-line"></div>
                              <div class="drag-time-pill ${this.dragAction.currentMinute < 75 ? "flip-down" : ""}">${formatTimeDisplay(this.dragAction.currentMinute)}</div>
                            </div>
                          `;
      })() : ""}
                  </div>
                </div>
              `;
    })}
          </div>
        </div>

        <!-- Footer / Legend -->
        <div class="card-footer">
          <div class="legend">
            <div class="legend-item">
              <div class="legend-swatch" style="background: ${getHeatColor(70, this.config.temperature_unit)};"></div>
              <span>Heat</span>
            </div>
            <div class="legend-item">
              <div class="legend-swatch" style="background: ${getCoolColor(72, this.config.temperature_unit)};"></div>
              <span>Cool</span>
            </div>
            <div class="legend-item">
              <div class="legend-swatch" style="background: #27272a; border: 1px solid #52525b;"></div>
              <span>Off (Gap)</span>
            </div>
          </div>

          <div style="display: flex; align-items: center; gap: 12px;">
            <button class="view-toggle-btn" @click=${this.toggleCompact} title="Toggle card height">
              <span>↕</span> ${this.isCompact ? "Full View" : "Compact View"}
            </button>
            <span>${this.isSaving ? "Saving..." : this.isEditMode ? "Editing • Drag to carve / click block to edit" : "Locked • Click ✎ Edit to make changes"}</span>
          </div>
        </div>

        <!-- Active Preset Edit Dialog Modal -->
        ${this.activeEditingBlock ? b`
              <preset-dialog
                .block=${this.activeEditingBlock}
                .temperatureUnit=${this.config.temperature_unit || "°F"}
                .minDeadband=${this.config.min_deadband || 2}
                .minTemp=${this.config.min_temp || 45}
                .maxTemp=${this.config.max_temp || 85}
                @save-block=${this.handleSaveBlock}
                @delete-block=${this.handleDeleteBlock}
                @split-block=${this.handleSplitBlock}
                @copy-block-to=${this.handleCopyBlockTo}
                @close-dialog=${() => this.activeEditingBlock = null}
              ></preset-dialog>
            ` : ""}
      </ha-card>
    `;
  }
};
_SchedulePresetCard.styles = i$3`
    :host {
      display: block;
      font-family: var(--paper-font-body1_-_font-family, Roboto, sans-serif);
      color: var(--primary-text-color, #e1e7ec);
      user-select: none;
      -webkit-user-select: none;
    }

    ha-card {
      background: var(--ha-card-background, var(--card-background-color, #181c24));
      border-radius: var(--ha-card-border-radius, 16px);
      border: 1px solid var(--divider-color, rgba(255, 255, 255, 0.08));
      padding: 14px 16px;
      overflow: hidden;
      display: flex;
      flex-direction: column;
      gap: 10px;
    }

    /* Card Header */
    .card-header-row {
      display: flex;
      justify-content: space-between;
      align-items: center;
      flex-wrap: nowrap;
      gap: 10px;
      margin: 0;
      padding: 0;
      min-width: 0;
    }

    .title-row {
      display: flex;
      align-items: center;
      gap: 10px;
      min-width: 0;
      flex: 1 1 auto;
      overflow: hidden;
    }

    .card-title {
      font-size: 1.25rem;
      font-weight: 600;
      color: var(--primary-text-color, #ffffff);
      margin: 0;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
      min-width: 0;
      flex-shrink: 1;
    }

    .yaml-badge {
      font-size: 0.72rem;
      padding: 3px 8px;
      border-radius: 6px;
      background: rgba(234, 179, 8, 0.15);
      color: #eab308;
      border: 1px solid rgba(234, 179, 8, 0.3);
      white-space: nowrap;
      flex-shrink: 0;
    }

    .header-actions {
      display: flex;
      align-items: center;
      gap: 8px;
      flex-shrink: 0;
    }

    .schedule-select {
      color-scheme: dark;
      background: rgba(255, 255, 255, 0.08);
      color: var(--primary-text-color, #ffffff);
      border: 1px solid rgba(255, 255, 255, 0.15);
      border-radius: 8px;
      padding: 6px 10px;
      font-size: 0.85rem;
      cursor: pointer;
      max-width: 200px;
    }
    .schedule-select:focus {
      outline: none;
      border-color: var(--primary-color, #3b82f6);
    }
    .schedule-select optgroup {
      background: var(--card-background-color, var(--ha-card-background, #1e293b));
      color: var(--secondary-text-color, #9ca3af);
      font-weight: 600;
    }
    .schedule-select option {
      background: var(--card-background-color, var(--ha-card-background, #1e293b));
      color: var(--primary-text-color, #ffffff);
      font-weight: normal;
    }

    .non-climate-notice {
      display: flex;
      align-items: center;
      gap: 8px;
      font-size: 0.78rem;
      color: #cbd5e1;
      background: rgba(100, 116, 139, 0.2);
      border: 1px solid rgba(148, 163, 184, 0.3);
      border-radius: 6px;
      padding: 6px 10px;
      margin-top: 10px;
    }

    .edit-toggle-btn {
      background: rgba(255, 255, 255, 0.06);
      border: 1px solid rgba(255, 255, 255, 0.12);
      color: var(--secondary-text-color, #9ca3af);
      font-size: 0.78rem;
      font-weight: 600;
      padding: 4px 10px;
      border-radius: 6px;
      cursor: pointer;
      display: inline-flex;
      align-items: center;
      gap: 5px;
      transition: all 0.15s ease-in-out;
    }
    .edit-toggle-btn:hover:not(:disabled) {
      background: rgba(255, 255, 255, 0.12);
      color: #fff;
    }
    .edit-toggle-btn.active {
      background: rgba(56, 189, 248, 0.18);
      border-color: #38bdf8;
      color: #38bdf8;
    }
    .edit-toggle-btn:disabled {
      opacity: 0.4;
      cursor: not-allowed;
    }

    /* Weekly Grid Layout */
    .timeline-container {
      display: flex;
      width: 100%;
      height: 580px;
      position: relative;
      background: rgba(0, 0, 0, 0.22);
      border-radius: 12px;
      border: 1px solid rgba(255, 255, 255, 0.06);
      overflow: hidden;
      transition: height 0.22s ease-in-out;
    }

    .timeline-container.editing {
      border-color: rgba(56, 189, 248, 0.45);
    }
    .timeline-container.editing .timeline-block {
      cursor: pointer;
    }
    .timeline-container:not(.editing) .timeline-block {
      cursor: default;
    }
    .timeline-container:not(.editing) .resize-handle {
      display: none;
    }

    .timeline-container.compact {
      height: 280px;
    }

    /* Y-Axis Time Labels */
    .time-axis {
      width: 50px;
      flex-shrink: 0;
      position: relative;
      height: 100%;
      border-right: 1px solid rgba(255, 255, 255, 0.08);
      padding-top: 32px; /* space for day header */
      box-sizing: border-box;
    }

    .time-tick {
      position: absolute;
      left: 6px;
      font-size: 0.72rem;
      color: var(--secondary-text-color, #8b949e);
      transform: translateY(-50%);
      pointer-events: none;
    }

    /* Day Columns Container */
    .days-container {
      flex: 1;
      display: grid;
      grid-template-columns: repeat(7, 1fr);
      height: 100%;
      position: relative;
    }

    .day-column {
      display: flex;
      flex-direction: column;
      height: 100%;
      border-right: 1px solid rgba(255, 255, 255, 0.05);
      position: relative;
    }
    .day-column:last-child {
      border-right: none;
    }

    .day-header {
      height: 32px;
      display: flex;
      align-items: center;
      justify-content: center;
      font-size: 0.82rem;
      font-weight: 600;
      color: var(--secondary-text-color, #a1a1aa);
      border-bottom: 1px solid rgba(255, 255, 255, 0.08);
      background: rgba(255, 255, 255, 0.02);
    }
    .day-header.today {
      color: var(--primary-color, #38bdf8);
      font-weight: 700;
    }

    /* Day Track (00:00 to 24:00) */
    .day-track {
      flex: 1;
      position: relative;
      cursor: crosshair;
      touch-action: none;
    }

    .timeline-container:not(.editing) .day-track {
      cursor: default;
      touch-action: pan-y;
    }

    .timeline-container:not(.editing) .schedule-cell {
      cursor: default;
      touch-action: pan-y;
    }

    .timeline-container.editing .day-track {
      touch-action: none;
    }

    .timeline-container.editing .schedule-cell {
      cursor: pointer;
      touch-action: none;
    }

    /* Background 2-hour grid lines */
    .grid-line {
      position: absolute;
      left: 0;
      right: 0;
      height: 1px;
      background: rgba(255, 255, 255, 0.04);
      pointer-events: none;
    }

    /* Individual Block Cell */
    .schedule-cell {
      position: absolute;
      left: 3px;
      right: 3px;
      border-radius: 6px;
      overflow: hidden;
      cursor: pointer;
      box-shadow: 0 2px 4px rgba(0, 0, 0, 0.35);
      transition: box-shadow 0.15s, border-color 0.15s;
      border: 1px solid rgba(255, 255, 255, 0.15);
      box-sizing: border-box;
      display: flex;
    }

    .schedule-cell:hover {
      box-shadow: 0 4px 8px rgba(0, 0, 0, 0.5);
      border-color: rgba(255, 255, 255, 0.4);
      z-index: 10;
    }

    /* Stacked (Normal / Tall duration) */
    .schedule-cell.stacked {
      flex-direction: column;
    }

    .schedule-cell.stacked .cool-band,
    .schedule-cell.stacked .heat-band {
      flex: 1;
      width: 100%;
      display: flex;
      align-items: center;
      justify-content: center;
      font-size: 0.76rem;
      font-weight: 700;
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
    }

    /* Side-by-side (Rotated for short / horizontal duration) */
    .schedule-cell.side-by-side {
      flex-direction: row;
    }

    .schedule-cell.side-by-side .heat-band,
    .schedule-cell.side-by-side .cool-band {
      flex: 1;
      height: 100%;
      min-height: 0;
      display: flex;
      align-items: center;
      justify-content: center;
      font-size: 0.65rem;
      font-weight: 700;
      line-height: 1;
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
    }

    /* Resize Handles */
    .resize-handle {
      position: absolute;
      left: 0;
      right: 0;
      height: 8px;
      z-index: 20;
      cursor: ns-resize;
    }
    .resize-handle.top {
      top: 0;
    }
    .resize-handle.bottom {
      bottom: 0;
    }
    .resize-handle:hover {
      background: rgba(255, 255, 255, 0.25);
    }

    /* Off / Neutral block */
    .cell-off {
      background: #27272a !important;
      color: #71717a !important;
      display: flex;
      align-items: center;
      justify-content: center;
      font-size: 0.75rem;
      font-weight: 600;
    }

    /* Generic non-climate block */
    .cell-generic {
      background: rgba(100, 116, 139, 0.35) !important;
      border: 1px dashed rgba(148, 163, 184, 0.7) !important;
      color: var(--secondary-text-color, #94a3b8) !important;
      display: flex;
    }
    .cell-generic:hover {
      background: rgba(100, 116, 139, 0.5) !important;
      border-color: #cbd5e1 !important;
    }
    .generic-cell-content {
      flex: 1;
      display: flex;
      align-items: center;
      justify-content: center;
      font-size: 0.68rem;
      font-weight: 600;
      color: #cbd5e1;
    }

    /* Carve preview overlay */
    .carve-preview {
      position: absolute;
      left: 3px;
      right: 3px;
      border: 2px dashed var(--primary-color, #38bdf8);
      background: rgba(56, 189, 248, 0.28);
      border-radius: 6px;
      pointer-events: none;
      z-index: 25;
      box-sizing: border-box;
      display: flex;
      align-items: center;
      justify-content: center;
    }

    .carve-preview-label {
      font-size: 0.72rem;
      font-weight: 700;
      color: #fff;
      background: rgba(0, 0, 0, 0.75);
      padding: 2px 6px;
      border-radius: 4px;
      white-space: nowrap;
    }

    /* Floating time indicator while dragging edges */
    .drag-time-indicator {
      position: absolute;
      left: -8px;
      right: -8px;
      height: 0;
      pointer-events: none;
      z-index: 50;
      display: flex;
      align-items: center;
      justify-content: center;
      transform: translateY(-50%);
    }

    .drag-time-line {
      position: absolute;
      left: 0;
      right: 0;
      height: 2px;
      background: var(--primary-color, #38bdf8);
      box-shadow: 0 0 8px rgba(56, 189, 248, 0.9);
    }

    .drag-time-pill {
      position: relative;
      background: #090d16;
      color: #38bdf8;
      border: 1.5px solid #38bdf8;
      padding: 3px 8px;
      border-radius: 8px;
      font-size: 0.76rem;
      font-weight: 700;
      box-shadow: 0 4px 12px rgba(0, 0, 0, 0.85);
      white-space: nowrap;
      letter-spacing: 0.5px;
      transform: translateY(-20px); /* Floats above the cursor and guideline */
      transition: transform 0.1s ease;
    }

    .drag-time-pill::after {
      content: '';
      position: absolute;
      bottom: -5px;
      left: 50%;
      transform: translateX(-50%);
      width: 0;
      height: 0;
      border-left: 5px solid transparent;
      border-right: 5px solid transparent;
      border-top: 5px solid #38bdf8;
    }

    /* Flip downward when dragging near the top of the day */
    .drag-time-pill.flip-down {
      transform: translateY(20px);
    }

    .drag-time-pill.flip-down::after {
      bottom: auto;
      top: -5px;
      border-top: none;
      border-bottom: 5px solid #38bdf8;
    }

    /* Footer hints */
    .card-footer {
      display: flex;
      justify-content: space-between;
      align-items: center;
      font-size: 0.78rem;
      color: var(--secondary-text-color, #71717a);
      padding: 0 4px;
    }

    .legend {
      display: flex;
      align-items: center;
      gap: 12px;
    }

    .legend-item {
      display: flex;
      align-items: center;
      gap: 5px;
    }

    .legend-swatch {
      width: 12px;
      height: 12px;
      border-radius: 3px;
    }

    .view-toggle-btn {
      display: inline-flex;
      align-items: center;
      gap: 5px;
      padding: 4px 10px;
      border-radius: 6px;
      background: rgba(255, 255, 255, 0.06);
      border: 1px solid rgba(255, 255, 255, 0.12);
      color: var(--secondary-text-color, #9ca3af);
      font-size: 0.75rem;
      font-weight: 500;
      cursor: pointer;
      transition: all 0.15s;
    }
    .view-toggle-btn:hover {
      background: rgba(255, 255, 255, 0.15);
      color: #fff;
    }
  `;
let SchedulePresetCard = _SchedulePresetCard;
__decorateClass$4([
  n2({ attribute: false })
], SchedulePresetCard.prototype, "hass");
__decorateClass$4([
  r()
], SchedulePresetCard.prototype, "config");
__decorateClass$4([
  r()
], SchedulePresetCard.prototype, "schedules");
__decorateClass$4([
  r()
], SchedulePresetCard.prototype, "selectedScheduleId");
__decorateClass$4([
  r()
], SchedulePresetCard.prototype, "blocksByDay");
__decorateClass$4([
  r()
], SchedulePresetCard.prototype, "activeEditingBlock");
__decorateClass$4([
  r()
], SchedulePresetCard.prototype, "isSaving");
__decorateClass$4([
  r()
], SchedulePresetCard.prototype, "isYamlSchedule");
__decorateClass$4([
  r()
], SchedulePresetCard.prototype, "isCompact");
__decorateClass$4([
  r()
], SchedulePresetCard.prototype, "isEditMode");
__decorateClass$4([
  r()
], SchedulePresetCard.prototype, "isForeign");
if (!customElements.get("schedule-preset-card")) {
  customElements.define("schedule-preset-card", SchedulePresetCard);
}
window.customCards = window.customCards || [];
window.customCards.push({
  type: "schedule-preset-card",
  name: "Climate Preset Schedule Card",
  description: "Visual 7-day schedule editor for climate dual-setpoints and native HA schedule entities.",
  preview: true
});
var __defProp$3 = Object.defineProperty;
var __decorateClass$3 = (decorators, target, key, kind) => {
  var result = void 0;
  for (var i2 = decorators.length - 1, decorator; i2 >= 0; i2--)
    if (decorator = decorators[i2])
      result = decorator(target, key, result) || result;
  if (result) __defProp$3(target, key, result);
  return result;
};
const _HvacFusionStatusEditor = class _HvacFusionStatusEditor extends i {
  setConfig(config) {
    this._config = {
      show_schedule: true,
      show_boost: true,
      show_diagnostics: true,
      diagnostics_expanded_by_default: false,
      diagnostic_attributes: [...DEFAULT_STATUS_DIAGNOSTICS],
      ...config,
      type: "custom:hvac-fusion-status-card"
    };
  }
  _valueChanged(key, value) {
    if (!this._config) return;
    this._config = {
      ...this._config,
      [key]: value
    };
    this.dispatchEvent(
      new CustomEvent("config-changed", {
        detail: { config: this._config },
        bubbles: true,
        composed: true
      })
    );
  }
  _toggleDiagnosticAttribute(attrKey, checked) {
    const current = this._config.diagnostic_attributes || DEFAULT_STATUS_DIAGNOSTICS;
    let next;
    if (checked) {
      next = current.includes(attrKey) ? [...current] : [...current, attrKey];
    } else {
      next = current.filter((k2) => k2 !== attrKey);
    }
    this._valueChanged("diagnostic_attributes", next);
  }
  render() {
    var _a2;
    if (!this._config) return b``;
    const climateEntities = Object.keys(((_a2 = this.hass) == null ? void 0 : _a2.states) || {}).filter((entityId) => entityId.startsWith("climate.")).sort();
    const selectedAttrs = this._config.diagnostic_attributes || DEFAULT_STATUS_DIAGNOSTICS;
    return b`
      <div class="editor-container">
        <!-- Target Climate Entity -->
        <div class="form-row">
          <label class="form-label">Space Climate Entity (Required)</label>
          <select
            class="form-select"
            .value=${this._config.entity || ""}
            @change=${(e2) => this._valueChanged("entity", e2.target.value)}
          >
            <option value="">(Select a climate entity...)</option>
            ${climateEntities.map((id) => {
      var _a3, _b, _c;
      const stateObj = (_a3 = this.hass) == null ? void 0 : _a3.states[id];
      const friendlyName = ((_b = stateObj == null ? void 0 : stateObj.attributes) == null ? void 0 : _b.friendly_name) || id;
      const isHvacFusion = ((_c = stateObj == null ? void 0 : stateObj.attributes) == null ? void 0 : _c.current_boost) !== void 0;
      return b`
                <option value=${id} ?selected=${this._config.entity === id}>
                  ${friendlyName} (${id}) ${isHvacFusion ? "⚡" : ""}
                </option>
              `;
    })}
          </select>
          <span style="font-size: 0.75rem; color: var(--secondary-text-color, #9ca3af);">
            Bound space entity (e.g. climate.living_room_space).
          </span>
        </div>

        <!-- Custom Card Title -->
        <div class="form-row">
          <label class="form-label">Card Title (optional override)</label>
          <input
            type="text"
            class="form-input"
            placeholder="e.g. Living Room Space"
            .value=${this._config.title || ""}
            @input=${(e2) => this._valueChanged("title", e2.target.value)}
          />
        </div>

        <!-- Section 1 & 2 & 3 Visibility Toggles -->
        <div class="form-row">
          <span class="section-title">Card Sections</span>
          <div class="checkbox-group">
            <label class="checkbox-item">
              <input
                type="checkbox"
                ?checked=${this._config.show_schedule !== false}
                @change=${(e2) => this._valueChanged("show_schedule", e2.target.checked)}
              />
              <span>Show 24-Hour Schedule Timeline</span>
            </label>

            <label class="checkbox-item">
              <input
                type="checkbox"
                ?checked=${this._config.show_boost !== false}
                @change=${(e2) => this._valueChanged("show_boost", e2.target.checked)}
              />
              <span>Show Temporary Comfort Bump Toolbar</span>
            </label>

            <label class="checkbox-item">
              <input
                type="checkbox"
                ?checked=${this._config.show_diagnostics !== false}
                @change=${(e2) => this._valueChanged("show_diagnostics", e2.target.checked)}
              />
              <span>Show Space Details & Diagnostics Accordion</span>
            </label>
          </div>
        </div>

        <!-- Space Diagnostics Attributes Checklist -->
        ${this._config.show_diagnostics !== false ? b`
              <div class="form-row">
                <span class="section-title">Space Diagnostic Attributes to Display</span>
                <div class="checkbox-group">
                  <label class="checkbox-item">
                    <input
                      type="checkbox"
                      ?checked=${selectedAttrs.includes("phase")}
                      @change=${(e2) => this._toggleDiagnosticAttribute(
      "phase",
      e2.target.checked
    )}
                    />
                    <span>System Phase (Plateau Maintenance / Recovery / Ventilation)</span>
                  </label>

                  <label class="checkbox-item">
                    <input
                      type="checkbox"
                      ?checked=${selectedAttrs.includes("active_producer")}
                      @change=${(e2) => this._toggleDiagnosticAttribute(
      "active_producer",
      e2.target.checked
    )}
                    />
                    <span>Active Producer (e.g. Heat Pump, Boiler)</span>
                  </label>

                  <label class="checkbox-item">
                    <input
                      type="checkbox"
                      ?checked=${selectedAttrs.includes("rapid_recovery")}
                      @change=${(e2) => this._toggleDiagnosticAttribute(
      "rapid_recovery",
      e2.target.checked
    )}
                    />
                    <span>Rapid Recovery (All-sources recovery override status)</span>
                  </label>

                  <label class="checkbox-item">
                    <input
                      type="checkbox"
                      ?checked=${selectedAttrs.includes("economic_crossover_temp")}
                      @change=${(e2) => this._toggleDiagnosticAttribute(
      "economic_crossover_temp",
      e2.target.checked
    )}
                    />
                    <span>Economic Crossover Temp (Per-space HP/boiler break-even)</span>
                  </label>

                  <label class="checkbox-item">
                    <input
                      type="checkbox"
                      ?checked=${selectedAttrs.includes("temp_confidence_range")}
                      @change=${(e2) => this._toggleDiagnosticAttribute(
      "temp_confidence_range",
      e2.target.checked
    )}
                    />
                    <span>Temperature Confidence Range (Uncertainty bounds & degraded alert)</span>
                  </label>

                  <label class="checkbox-item">
                    <input
                      type="checkbox"
                      ?checked=${selectedAttrs.includes("physical_temperature")}
                      @change=${(e2) => this._toggleDiagnosticAttribute(
      "physical_temperature",
      e2.target.checked
    )}
                    />
                    <span>Space Average Temperature (Average across rooms without occupancy weighting)</span>
                  </label>

                  <label class="checkbox-item">
                    <input
                      type="checkbox"
                      ?checked=${selectedAttrs.includes("temp_sensor_contributions")}
                      @change=${(e2) => this._toggleDiagnosticAttribute(
      "temp_sensor_contributions",
      e2.target.checked
    )}
                    />
                    <span>Temperature Sensor Contributions (Grouped-by-room sensor weights)</span>
                  </label>

                  <label class="checkbox-item">
                    <input
                      type="checkbox"
                      ?checked=${selectedAttrs.includes("explanation")}
                      @change=${(e2) => this._toggleDiagnosticAttribute(
      "explanation",
      e2.target.checked
    )}
                    />
                    <span>Dispatch Explanation (Live explanation string from coordinator)</span>
                  </label>

                  <label class="checkbox-item">
                    <input
                      type="checkbox"
                      ?checked=${selectedAttrs.includes("window_open")}
                      @change=${(e2) => this._toggleDiagnosticAttribute(
      "window_open",
      e2.target.checked
    )}
                    />
                    <span>Window / Door Interlock (Open vs Closed)</span>
                  </label>

                  <label class="checkbox-item">
                    <input
                      type="checkbox"
                      ?checked=${selectedAttrs.includes("active_delivery_units")}
                      @change=${(e2) => this._toggleDiagnosticAttribute(
      "active_delivery_units",
      e2.target.checked
    )}
                    />
                    <span>Active Delivery Units (Indoor heads / hydronic loops)</span>
                  </label>

                  <label class="checkbox-item">
                    <input
                      type="checkbox"
                      ?checked=${selectedAttrs.includes("cycling_emitters")}
                      @change=${(e2) => this._toggleDiagnosticAttribute(
      "cycling_emitters",
      e2.target.checked
    )}
                    />
                    <span>Cycling Emitters (Emitters clamped by limit hysteresis)</span>
                  </label>

                  <label class="checkbox-item">
                    <input
                      type="checkbox"
                      ?checked=${selectedAttrs.includes("in_recovery")}
                      @change=${(e2) => this._toggleDiagnosticAttribute(
      "in_recovery",
      e2.target.checked
    )}
                    />
                    <span>Setback Recovery State</span>
                  </label>

                  <hr style="border: 0; border-top: 1px solid var(--divider-color, rgba(255, 255, 255, 0.08)); margin: 4px 0;" />

                  <label class="checkbox-item">
                    <input
                      type="checkbox"
                      ?checked=${Boolean(this._config.diagnostics_expanded_by_default)}
                      @change=${(e2) => this._valueChanged(
      "diagnostics_expanded_by_default",
      e2.target.checked
    )}
                    />
                    <span style="font-weight: 500; color: var(--secondary-text-color, #9ca3af);">
                      Expand diagnostics by default (instead of collapsed)
                    </span>
                  </label>
                </div>
              </div>
            ` : ""}
      </div>
    `;
  }
};
_HvacFusionStatusEditor.styles = i$3`
    :host {
      display: block;
      font-family: var(--paper-font-body1_-_font-family, Roboto, sans-serif);
      color: var(--primary-text-color, #e1e7ec);
    }

    .editor-container {
      display: flex;
      flex-direction: column;
      gap: 16px;
      padding: 12px 4px;
    }

    .form-row {
      display: flex;
      flex-direction: column;
      gap: 6px;
    }

    .form-label {
      font-size: 0.88rem;
      font-weight: 500;
      color: var(--secondary-text-color, #9ca3af);
    }

    .form-input,
    .form-select {
      background: var(--input-idle-line-color, rgba(255, 255, 255, 0.08));
      color: var(--primary-text-color, #ffffff);
      border: 1px solid var(--divider-color, rgba(255, 255, 255, 0.15));
      border-radius: 8px;
      padding: 10px 12px;
      font-size: 0.92rem;
      box-sizing: border-box;
      width: 100%;
      outline: none;
      transition: border-color 0.15s;
    }

    .form-input:focus,
    .form-select:focus {
      border-color: var(--primary-color, #38bdf8);
    }

    .form-select {
      color-scheme: dark;
    }
    .form-select optgroup {
      background: var(--card-background-color, var(--ha-card-background, #1e293b));
      color: var(--secondary-text-color, #9ca3af);
    }
    .form-select option {
      background: var(--card-background-color, var(--ha-card-background, #1e293b));
      color: var(--primary-text-color, #ffffff);
    }

    .checkbox-group {
      display: flex;
      flex-direction: column;
      gap: 8px;
      background: rgba(255, 255, 255, 0.02);
      border: 1px solid var(--divider-color, rgba(255, 255, 255, 0.08));
      border-radius: 8px;
      padding: 12px;
    }

    .checkbox-item {
      display: flex;
      align-items: center;
      gap: 10px;
      cursor: pointer;
      font-size: 0.88rem;
      color: var(--primary-text-color, #f1f5f9);
    }

    .checkbox-item input[type='checkbox'] {
      width: 16px;
      height: 16px;
      cursor: pointer;
      accent-color: var(--primary-color, #38bdf8);
    }

    .section-title {
      font-size: 0.85rem;
      font-weight: 600;
      color: var(--primary-color, #38bdf8);
      margin-top: 4px;
    }
  `;
let HvacFusionStatusEditor = _HvacFusionStatusEditor;
__decorateClass$3([
  n2({ attribute: false })
], HvacFusionStatusEditor.prototype, "hass");
__decorateClass$3([
  r()
], HvacFusionStatusEditor.prototype, "_config");
if (!customElements.get("hvac-fusion-status-editor")) {
  customElements.define("hvac-fusion-status-editor", HvacFusionStatusEditor);
}
if (!customElements.get("climate-preset-timeline-editor")) {
  customElements.define(
    "climate-preset-timeline-editor",
    class extends HvacFusionStatusEditor {
    }
  );
}
var __defProp$2 = Object.defineProperty;
var __decorateClass$2 = (decorators, target, key, kind) => {
  var result = void 0;
  for (var i2 = decorators.length - 1, decorator; i2 >= 0; i2--)
    if (decorator = decorators[i2])
      result = decorator(target, key, result) || result;
  if (result) __defProp$2(target, key, result);
  return result;
};
const _HvacFusionStatusCard = class _HvacFusionStatusCard extends i {
  constructor() {
    super(...arguments);
    this.schedules = [];
    this.activeScheduleId = "";
    this.currentPresetMode = "";
    this.isManual = false;
    this.isYamlSchedule = false;
    this.isForeign = false;
    this.scheduleNotFound = false;
    this._lastLoadedScheduleHash = "";
    this._lastScheduleStateUpdated = "";
    this.blocksByDay = {
      monday: [],
      tuesday: [],
      wednesday: [],
      thursday: [],
      friday: [],
      saturday: [],
      sunday: []
    };
    this.selectedDayIndex = ((/* @__PURE__ */ new Date()).getDay() + 6) % 7;
    this.diagnosticsExpanded = false;
    this._lastTodayIndex = ((/* @__PURE__ */ new Date()).getDay() + 6) % 7;
    this._handleVisibilityChange = () => {
      if (typeof document !== "undefined" && !document.hidden) {
        this._checkDayRollover();
        this.requestUpdate();
      }
    };
  }
  _checkDayRollover() {
    const currentTodayIndex = ((/* @__PURE__ */ new Date()).getDay() + 6) % 7;
    if (currentTodayIndex !== this._lastTodayIndex) {
      this._lastTodayIndex = currentTodayIndex;
      this.selectedDayIndex = currentTodayIndex;
    }
  }
  static async getConfigElement() {
    return document.createElement("hvac-fusion-status-editor");
  }
  static getStubConfig() {
    return {
      type: "custom:hvac-fusion-status-card",
      title: "",
      entity: "",
      show_schedule: true,
      show_boost: true,
      show_diagnostics: true,
      diagnostics_expanded_by_default: false,
      diagnostic_attributes: [...DEFAULT_STATUS_DIAGNOSTICS]
    };
  }
  connectedCallback() {
    var _a2;
    super.connectedCallback();
    this._checkDayRollover();
    this._timer = setInterval(() => {
      this._checkDayRollover();
      this.requestUpdate();
    }, 3e4);
    if (typeof document !== "undefined") {
      document.addEventListener("visibilitychange", this._handleVisibilityChange);
    }
    this._unsubscribeSync = subscribeScheduleUpdates(() => {
      this.refreshSchedules(true);
    });
    if ((_a2 = this.config) == null ? void 0 : _a2.diagnostics_expanded_by_default) {
      this.diagnosticsExpanded = true;
    }
  }
  disconnectedCallback() {
    super.disconnectedCallback();
    if (this._timer) clearInterval(this._timer);
    if (this._unsubscribeSync) this._unsubscribeSync();
    if (this._trackResizeObserver) {
      this._trackResizeObserver.disconnect();
      this._trackResizeObserver = void 0;
      this._observedTrackEl = void 0;
    }
    if (typeof document !== "undefined") {
      document.removeEventListener("visibilitychange", this._handleVisibilityChange);
    }
  }
  setConfig(config) {
    if (!config) throw new Error("Invalid configuration");
    this.config = {
      show_schedule: true,
      show_boost: true,
      show_diagnostics: true,
      diagnostics_expanded_by_default: false,
      diagnostic_attributes: [...DEFAULT_STATUS_DIAGNOSTICS],
      ...config
    };
    if (this.config.diagnostics_expanded_by_default) {
      this.diagnosticsExpanded = true;
    }
  }
  willUpdate(changedProps) {
    if (changedProps.has("hass") && this.hass) {
      this.syncWithClimateEntity();
    }
  }
  updated() {
    this._ensureTrackResizeObserver();
    this._updateBandLabelVisibility();
  }
  _ensureTrackResizeObserver() {
    if (typeof ResizeObserver === "undefined") return;
    const trackEl = this.renderRoot.querySelector(".timeline-track-wrap");
    if (trackEl === this._observedTrackEl) return;
    if (this._trackResizeObserver) {
      this._trackResizeObserver.disconnect();
    }
    this._observedTrackEl = trackEl ?? void 0;
    if (trackEl) {
      this._trackResizeObserver = new ResizeObserver(() => {
        this._updateBandLabelVisibility();
      });
      this._trackResizeObserver.observe(trackEl);
    }
  }
  _updateBandLabelVisibility() {
    const bands = this.renderRoot.querySelectorAll(".band-half, .band-single");
    for (const band of bands) {
      const label = band.querySelector(".band-label");
      if (!label) continue;
      const availableWidth = band.clientWidth - 2;
      const textWidth = label.getBoundingClientRect().width;
      label.style.visibility = availableWidth > 0 && textWidth <= availableWidth ? "visible" : "hidden";
    }
  }
  async syncWithClimateEntity() {
    var _a2, _b, _c;
    if (!this.hass || !((_a2 = this.config) == null ? void 0 : _a2.entity)) return;
    const stateObj = this.hass.states[this.config.entity];
    if (!stateObj) return;
    const preset = stateObj.attributes.preset_mode || "manual";
    this.currentPresetMode = preset;
    this.isManual = preset === "manual";
    const activeSchedule = stateObj.attributes.active_schedule;
    let targetScheduleId = activeSchedule;
    if (!targetScheduleId && stateObj.attributes.presets) {
      targetScheduleId = stateObj.attributes.presets[preset];
    }
    if (targetScheduleId && targetScheduleId !== this.activeScheduleId) {
      this.activeScheduleId = targetScheduleId;
      this._lastScheduleStateUpdated = ((_b = this.hass.states[targetScheduleId]) == null ? void 0 : _b.last_updated) || "";
      await this.refreshSchedules(false);
    } else if (this.activeScheduleId) {
      const schedUpdated = ((_c = this.hass.states[this.activeScheduleId]) == null ? void 0 : _c.last_updated) || "";
      if (schedUpdated && schedUpdated !== this._lastScheduleStateUpdated) {
        this._lastScheduleStateUpdated = schedUpdated;
        await this.refreshSchedules(true);
      }
    }
  }
  async refreshSchedules(forceRefresh = false) {
    if (!this.hass) return;
    try {
      this.schedules = await fetchScheduleList(this.hass);
      this.loadActiveSchedule(forceRefresh);
    } catch (e2) {
      console.error("[HvacFusionStatusCard] Failed to fetch schedules:", e2);
    }
  }
  async loadActiveSchedule(force = false) {
    if (!this.activeScheduleId || !this.hass) {
      this.scheduleNotFound = true;
      return;
    }
    const schedule = await findScheduleInList(this.schedules, this.activeScheduleId, this.hass);
    if (!schedule) {
      this.scheduleNotFound = true;
      return;
    }
    this.scheduleNotFound = false;
    this.isYamlSchedule = schedule.id.startsWith("yaml_");
    this.isForeign = isForeignSchedule(schedule);
    const scheduleHash = JSON.stringify(schedule);
    if (!force && scheduleHash === this._lastLoadedScheduleHash) {
      return;
    }
    this._lastLoadedScheduleHash = scheduleHash;
    this.blocksByDay = convertToInternalBlocks(schedule);
  }
  changeDay(offset) {
    this.selectedDayIndex = (this.selectedDayIndex + offset + 7) % 7;
  }
  async triggerComfortBoost(feeling) {
    var _a2, _b, _c;
    if (!this.hass || !((_a2 = this.config) == null ? void 0 : _a2.entity) || !((_c = (_b = this.hass.services) == null ? void 0 : _b.hvac_fusion) == null ? void 0 : _c.comfort_boost)) {
      return;
    }
    try {
      await this.hass.callService("hvac_fusion", "comfort_boost", {
        entity_id: this.config.entity,
        feeling,
        delta_f: 2,
        duration_minutes: 120,
        decay: true
      });
    } catch (err) {
      console.error("[HvacFusionStatusCard] Failed to trigger comfort boost:", err);
    }
  }
  async clearComfortBoost() {
    var _a2, _b, _c;
    if (!this.hass || !((_a2 = this.config) == null ? void 0 : _a2.entity) || !((_c = (_b = this.hass.services) == null ? void 0 : _b.hvac_fusion) == null ? void 0 : _c.clear_comfort_boost)) {
      return;
    }
    try {
      await this.hass.callService("hvac_fusion", "clear_comfort_boost", {
        entity_id: this.config.entity
      });
    } catch (err) {
      console.error("[HvacFusionStatusCard] Failed to clear comfort boost:", err);
    }
  }
  render() {
    var _a2, _b, _c, _d, _e, _f, _g, _h, _i;
    if (!((_a2 = this.config) == null ? void 0 : _a2.entity)) {
      return b`
        <ha-card>
          <div style="padding: 16px; text-align: center; color: var(--secondary-text-color);">
            Please configure a target space climate entity.
          </div>
        </ha-card>
      `;
    }
    const stateObj = (_b = this.hass) == null ? void 0 : _b.states[this.config.entity];
    const friendlyName = this.config.title || ((_c = stateObj == null ? void 0 : stateObj.attributes) == null ? void 0 : _c.friendly_name) || this.config.entity.replace("climate.", "").replace(/_/g, " ");
    const currentBoost = Number(((_d = stateObj == null ? void 0 : stateObj.attributes) == null ? void 0 : _d.current_boost) || 0);
    const hasBoost = Math.abs(currentBoost) >= 0.1;
    const rapidRecoveryActive = Boolean((_e = stateObj == null ? void 0 : stateObj.attributes) == null ? void 0 : _e.rapid_recovery);
    const rapidRemaining = (_f = stateObj == null ? void 0 : stateObj.attributes) == null ? void 0 : _f.rapid_recovery_remaining_minutes;
    const rapidChipTitle = rapidRemaining !== void 0 && rapidRemaining !== null ? `Rapid Recovery active (${rapidRemaining}m remaining)` : "Rapid Recovery active (all viable heat sources)";
    const selectedDay = DAYS_OF_WEEK[this.selectedDayIndex];
    const dayLabel = DAY_LABELS[selectedDay];
    const todayIndex = ((/* @__PURE__ */ new Date()).getDay() + 6) % 7;
    const isViewingToday = this.selectedDayIndex === todayIndex;
    const dayBlocks = this.blocksByDay[selectedDay] || [];
    const now = /* @__PURE__ */ new Date();
    const nowMinutes = now.getHours() * 60 + now.getMinutes();
    const nowPct = Math.min(100, Math.max(0, nowMinutes / 1440 * 100));
    return b`
      <ha-card>
        <!-- Card Header -->
        <div class="header">
          <div class="header-left">
            <span class="card-title" title="${friendlyName}">${friendlyName}</span>
            <span
              class="preset-chip ${this.isManual ? "manual" : ""}"
              title="${this.isManual ? "Manual Hold Mode" : this.currentPresetMode}"
            >
              ${this.isManual ? "⚠️ Manual Hold" : `🎯 ${this.currentPresetMode}`}
            </span>
            ${rapidRecoveryActive ? b`
                  <span class="rapid-chip" title="${rapidChipTitle}">
                    ⚡ Rapid Recovery
                  </span>
                ` : ""}
          </div>

          <!-- Day Navigation -->
          <div class="day-nav">
            <button class="nav-btn" @click=${() => this.changeDay(-1)} title="Previous Day">‹</button>
            <span class="day-label">${isViewingToday ? `Today (${dayLabel.short})` : dayLabel.short}</span>
            <button class="nav-btn" @click=${() => this.changeDay(1)} title="Next Day">›</button>
          </div>
        </div>

        <!-- Section 1: 24h Schedule Timeline -->
        ${this.config.show_schedule !== false ? b`
              <div class="timeline-section">
                <div class="timeline-track-wrap">
                  <!-- Status Overlays -->
                  ${this.isManual ? b`<div class="overlay-msg"><span>⏸️ Manual Hold Active — No schedule running</span></div>` : this.isYamlSchedule ? b`<div class="overlay-msg"><span>📄 YAML Schedule Active — Read-only</span></div>` : this.isForeign ? b`<div class="overlay-msg"><span>⚠️ Non-HVAC Schedule Active — Read-only</span></div>` : this.scheduleNotFound ? b`<div class="overlay-msg"><span>Schedule not found for preset "${this.currentPresetMode}"</span></div>` : ""}

                  <!-- Timeline Blocks -->
                  ${dayBlocks.map((block) => {
      const left = block.startMinutes / 1440 * 100;
      const width = (block.endMinutes - block.startMinutes) / 1440 * 100;
      const timeRange = `${formatTimeDisplay(block.startMinutes)} – ${formatTimeDisplay(block.endMinutes)}`;
      const tooltip = block.isGeneric ? `Non-Climate Block: No HVAC targets (${timeRange})` : block.hvac_mode === "heat_cool" ? `Dual: Heat ${block.heat_to}°, Cool ${block.cool_to}° (${timeRange})` : block.hvac_mode === "heat" ? `Heat: ${block.heat_to}° (${timeRange})` : block.hvac_mode === "cool" ? `Cool: ${block.cool_to}° (${timeRange})` : `Off (${timeRange})`;
      if (block.hvac_mode === "heat_cool") {
        const isWide = block.endMinutes - block.startMinutes >= 180;
        return b`
                        <div class="timeline-block" style="left: ${left}%; width: ${width}%;" title=${tooltip}>
                          <div class="dual-band ${isWide ? "side-by-side" : ""}">
                            <div class="band-half" style="background: ${getCoolColor(block.cool_to)}; color: ${getCoolTextColor(block.cool_to)};">
                              <span class="band-label">${block.cool_to}°</span>
                            </div>
                            <div class="band-half" style="background: ${getHeatColor(block.heat_to)}; color: ${getHeatTextColor(block.heat_to)};">
                              <span class="band-label">${block.heat_to}°</span>
                            </div>
                          </div>
                        </div>
                      `;
      } else if (block.hvac_mode === "heat") {
        return b`
                        <div class="timeline-block" style="left: ${left}%; width: ${width}%;" title=${tooltip}>
                          <div class="band-single" style="background: ${getHeatColor(block.heat_to)}; color: ${getHeatTextColor(block.heat_to)};">
                            <span class="band-label">${block.heat_to}°</span>
                          </div>
                        </div>
                      `;
      } else if (block.hvac_mode === "cool") {
        return b`
                        <div class="timeline-block" style="left: ${left}%; width: ${width}%;" title=${tooltip}>
                          <div class="band-single" style="background: ${getCoolColor(block.cool_to)}; color: ${getCoolTextColor(block.cool_to)};">
                            <span class="band-label">${block.cool_to}°</span>
                          </div>
                        </div>
                      `;
      } else {
        return b`
                        <div class="timeline-block" style="left: ${left}%; width: ${width}%;" title=${tooltip}>
                          <div class="band-single" style="background: #334155; color: #94a3b8;">
                            <span class="band-label">OFF</span>
                          </div>
                        </div>
                      `;
      }
    })}

                  <!-- NOW Needle (shown only on today's view) -->
                  ${isViewingToday ? b`<div class="now-needle" style="left: ${nowPct}%;" title="Current Time"></div>` : ""}
                </div>

                <!-- Time Ticks -->
                <div class="time-ticks">
                  <span>12a</span>
                  <span>4a</span>
                  <span>8a</span>
                  <span>12p</span>
                  <span>4p</span>
                  <span>8p</span>
                  <span>12a</span>
                </div>
              </div>
            ` : ""}

        <!-- Section 2: Comfort Boost Toolbar -->
        ${this.config.show_boost !== false && Boolean((_i = (_h = (_g = this.hass) == null ? void 0 : _g.services) == null ? void 0 : _h.hvac_fusion) == null ? void 0 : _i.comfort_boost) ? b`
              <div class="boost-section">
                <div class="boost-header">
                  <span class="boost-title">🕒 Temporary Comfort Bump</span>
                  <span class="boost-subtitle">2-hour boost • Decays back to schedule</span>
                </div>
                <div class="boost-controls">
                  <button
                    class="boost-btn boost-btn-warm"
                    @click=${() => this.triggerComfortBoost("too_cold")}
                    title="Applies a temporary +2°F boost that automatically decays back to schedule"
                  >
                    🔥 Warmer (+2°)
                  </button>
                  <button
                    class="boost-btn boost-btn-cool"
                    @click=${() => this.triggerComfortBoost("too_hot")}
                    title="Applies a temporary -2°F cooling boost that automatically decays back to schedule"
                  >
                    ❄️ Cooler (-2°)
                  </button>

                  ${hasBoost ? b`
                        <div class="boost-pill ${currentBoost > 0 ? "warm" : "cool"}">
                          <span>${currentBoost > 0 ? "🔥" : "❄️"} ${currentBoost > 0 ? `+${currentBoost}` : currentBoost}°</span>
                          <button
                            class="boost-cancel-btn"
                            @click=${this.clearComfortBoost}
                            title="Cancel temporary boost and return to schedule"
                          >
                            ✕ Cancel
                          </button>
                        </div>
                      ` : ""}
                </div>
              </div>
            ` : ""}

        <!-- Section 3: Expandable Diagnostics & Attributes -->
        ${this.config.show_diagnostics !== false ? b`
              <div class="diagnostics-section">
                <button
                  class="diagnostics-toggle-btn"
                  @click=${() => this.diagnosticsExpanded = !this.diagnosticsExpanded}
                >
                  <span>ℹ️ Space Details & Diagnostics</span>
                  <span>${this.diagnosticsExpanded ? "▲ Hide" : "▼ Show"}</span>
                </button>

                ${this.diagnosticsExpanded ? b`
                      <div class="diagnostics-drawer">
                        <div class="diag-pills">
                          ${this.renderDiagnosticAttributes((stateObj == null ? void 0 : stateObj.attributes) || {})}
                        </div>
                        ${this.renderSensorContributions((stateObj == null ? void 0 : stateObj.attributes) || {})}
                      </div>
                    ` : ""}
              </div>
            ` : ""}
      </ha-card>
    `;
  }
  shouldShowAttribute(attrKey) {
    const list = this.config.diagnostic_attributes || DEFAULT_STATUS_DIAGNOSTICS;
    return list.includes(attrKey);
  }
  renderDiagnosticAttributes(attrs) {
    const pills = [];
    const pill = (label, value, color, tooltip) => b`
      <div class="diag-pill" title="${tooltip || `${label}: ${value}`}">
        <span class="diag-label">${label}:</span>
        <span class="diag-value" style="${color ? `color: ${color};` : ""}">${value}</span>
      </div>
    `;
    if (this.shouldShowAttribute("phase")) {
      const rawPhase = attrs.phase || "plateau_maintenance";
      const label = rawPhase.replace(/_/g, " ").replace(/\b\w/g, (c2) => c2.toUpperCase());
      pills.push(pill("System Phase", label));
    }
    if (this.shouldShowAttribute("active_producer")) {
      const producers = Array.isArray(attrs.active_producers) ? attrs.active_producers : attrs.active_producer ? String(attrs.active_producer).split(",").map((p2) => p2.trim()).filter(Boolean) : [];
      const label = producers.length > 1 ? "Active Producers" : "Active Producer";
      pills.push(pill(label, producers.length > 0 ? producers.join(", ") : "None (Idle)"));
    }
    if (this.shouldShowAttribute("rapid_recovery")) {
      const isRapid = Boolean(attrs.rapid_recovery);
      const isSupp = Boolean(attrs.supplemental_active);
      const rem = attrs.rapid_recovery_remaining_minutes;
      if (isRapid) {
        const suffix = typeof rem === "number" ? ` (${rem}m left)` : "";
        pills.push(pill("Rapid Recovery", `⚡ Active${suffix}`, "#fb923c"));
      } else if (isSupp) {
        pills.push(pill("Rapid Recovery", "Off (Supplemental Active)", "#fbbf24"));
      } else {
        pills.push(pill("Rapid Recovery", "Off"));
      }
    }
    if (this.shouldShowAttribute("economic_crossover_temp")) {
      const xover = attrs.economic_crossover_temp;
      const label = typeof xover === "number" && !Number.isNaN(xover) ? `${xover.toFixed(1)} °F` : "N/A";
      pills.push(pill("Economic Crossover", label));
    }
    if (this.shouldShowAttribute("temp_confidence_range")) {
      const range = attrs.temp_confidence_range;
      const isDegraded = Boolean(attrs.temp_sensor_degraded);
      if (Array.isArray(range) && range.length === 2 && typeof range[0] === "number" && typeof range[1] === "number") {
        const rangeStr = `${range[0].toFixed(1)}–${range[1].toFixed(1)} °F${isDegraded ? " ⚠️ Degraded" : ""}`;
        const unc = typeof attrs.temp_uncertainty_f === "number" ? ` (max uncertainty ±${attrs.temp_uncertainty_f.toFixed(1)} °F)` : "";
        pills.push(
          pill(
            "Temp Range",
            rangeStr,
            isDegraded ? "#fbbf24" : void 0,
            `Estimated confidence interval for the space temperature${unc}${isDegraded ? " — degraded sensor reliability" : ""}`
          )
        );
      }
    }
    if (this.shouldShowAttribute("physical_temperature")) {
      const phys = attrs.physical_temperature;
      if (typeof phys === "number" && !Number.isNaN(phys)) {
        pills.push(
          pill(
            "Space Average",
            `${phys.toFixed(1)} °F`,
            void 0,
            "Average room temperature across the space, without occupancy weighting (used for thermal-mass & cost tracking)"
          )
        );
      }
    }
    if (this.shouldShowAttribute("window_open")) {
      const isOpen = Boolean(attrs.window_open);
      pills.push(
        pill(
          "Window Interlock",
          isOpen ? "⚠️ Open (Paused)" : "Closed",
          isOpen ? "#f87171" : "#34d399"
        )
      );
    }
    if (this.shouldShowAttribute("explanation") && attrs.explanation) {
      pills.push(pill("Explanation", String(attrs.explanation)));
    }
    if (this.shouldShowAttribute("active_delivery_units")) {
      const units = attrs.active_delivery_units || [];
      pills.push(pill("Delivery Units", units.length > 0 ? units.join(", ") : "None"));
    }
    if (this.shouldShowAttribute("cycling_emitters")) {
      const cycling = attrs.cycling_emitters || [];
      pills.push(pill("Cycling Emitters", cycling.length > 0 ? cycling.join(", ") : "None"));
    }
    if (this.shouldShowAttribute("in_recovery")) {
      pills.push(pill("Recovery State", Boolean(attrs.in_recovery) ? "In Recovery" : "Normal"));
    }
    return pills;
  }
  getSensorDisplayName(entityId) {
    var _a2, _b, _c;
    const st = (_b = (_a2 = this.hass) == null ? void 0 : _a2.states) == null ? void 0 : _b[entityId];
    return String(((_c = st == null ? void 0 : st.attributes) == null ? void 0 : _c.friendly_name) || entityId);
  }
  formatSensorUncertainty(s2, roomDegraded) {
    if (roomDegraded || Array.isArray(s2.confidence_range) && s2.confidence_range.length === 2 && Math.abs(s2.temp_f - s2.confidence_range[0] - (s2.confidence_range[1] - s2.temp_f)) > 0.3) {
      return `[${s2.confidence_range[0].toFixed(1)}–${s2.confidence_range[1].toFixed(1)}°]`;
    }
    return `±${s2.sigma_f.toFixed(1)}°`;
  }
  renderRoomOccupancyBadge(room) {
    const occ = Number(room.occupied_certainty || 0);
    const unocc = Number(room.unoccupied_certainty || 0);
    if (room.contradiction) {
      return b`<span
        class="occ-badge mixed"
        title="Conflicting occupancy signals (Occupied ${occ}% / Empty ${unocc}%)"
        >Mixed</span
      >`;
    }
    if (occ >= 50) {
      return b`<span class="occ-badge occ" title="Occupied certainty ${occ}%">Occ</span>`;
    }
    if (unocc >= 50) {
      return b`<span
        class="occ-badge empty"
        title="Unoccupied certainty ${unocc}% (allowed to float)"
        >Empty</span
      >`;
    }
    if (occ > 0 || unocc > 0) {
      return b`<span
        class="occ-badge neutral"
        title="Transitioning (Occupied ${occ}% / Empty ${unocc}%)"
        >~</span
      >`;
    }
    if (room.has_occupancy_sensors) {
      return b`<span
        class="occ-badge neutral"
        title="Occupancy settling (neutral weight after restart or sensor unavailable)"
        >—</span
      >`;
    }
    return b`<span class="occ-badge neutral" title="No occupancy sensor in this room">—</span>`;
  }
  renderSensorContributions(attrs) {
    if (!this.shouldShowAttribute("temp_sensor_contributions")) {
      return "";
    }
    const rooms = Array.isArray(attrs.temp_sensor_contributions) ? attrs.temp_sensor_contributions : [];
    if (rooms.length === 0) {
      return "";
    }
    return b`
      <div class="sensor-contrib-section">
        <div class="sensor-contrib-header">
          <span>Temperature Sensors</span>
          <span>Weight</span>
        </div>
        ${rooms.map((room) => {
      const sensors = Array.isArray(room.sensors) ? room.sensors : [];
      const singleSensor = sensors.length === 1 ? sensors[0] : null;
      const pct = Math.max(0, Math.min(100, Number(room.weight_pct || 0)));
      const roomRange = Array.isArray(room.confidence_range) && room.confidence_range.length === 2 ? `${room.confidence_range[0].toFixed(1)}–${room.confidence_range[1].toFixed(1)} °F` : "";
      const singleTooltip = singleSensor ? `${this.getSensorDisplayName(singleSensor.entity_id)} (${singleSensor.entity_id}) · Range ${singleSensor.confidence_range[0].toFixed(1)}–${singleSensor.confidence_range[1].toFixed(1)} °F${singleSensor.outlier_flagged ? " · Outlier down-weighted" : ""}${singleSensor.stale_extra_sigma_f && singleSensor.stale_extra_sigma_f > 0 ? ` · Stale (+${singleSensor.stale_extra_sigma_f.toFixed(1)}°)` : ""}` : `${room.room_name} · Range ${roomRange}`;
      return b`
            <div class="sensor-room-group">
              <div class="sensor-room-row" title="${singleTooltip}">
                <div class="sensor-room-name">
                  <span class="sensor-name-truncate">${room.room_name}</span>
                  ${this.renderRoomOccupancyBadge(room)}
                </div>
                <span class="sensor-temp">${Number(room.temp_f).toFixed(1)} °F</span>
                <span class="sensor-sigma ${room.degraded ? "degraded" : ""}">
                  ${singleSensor ? this.formatSensorUncertainty(singleSensor, room.degraded) : room.degraded ? `[${roomRange.replace(" °F", "°")}] ⚠️` : ""}
                </span>
                <div class="weight-bar-track">
                  <div
                    class="weight-bar-fill ${room.degraded ? "degraded" : ""}"
                    style="width: ${pct}%;"
                  ></div>
                </div>
                <span class="weight-pct">${Math.round(pct)}%</span>
              </div>

              ${!singleSensor ? sensors.map((s2) => {
        const sName = this.getSensorDisplayName(s2.entity_id);
        const sTip = `${sName} (${s2.entity_id}) · ${s2.kind} · Range ${s2.confidence_range[0].toFixed(1)}–${s2.confidence_range[1].toFixed(1)} °F · ${s2.room_weight_pct.toFixed(0)}% of room (${s2.weight_pct.toFixed(0)}% of space)${s2.outlier_flagged ? " · Outlier" : ""}`;
        return b`
                      <div class="sensor-subrow" title="${sTip}">
                        <span class="sensor-subrow-name">
                          ${sName}${s2.outlier_flagged ? b`<span class="sensor-flag">outlier</span>` : ""}
                        </span>
                        <span>${Number(s2.temp_f).toFixed(1)} °F</span>
                        <span class="sensor-sigma ${room.degraded ? "degraded" : ""}">
                          ${this.formatSensorUncertainty(s2, room.degraded)}
                        </span>
                        <span class="weight-pct">${Math.round(Number(s2.weight_pct || 0))}%</span>
                      </div>
                    `;
      }) : ""}
            </div>
          `;
    })}
      </div>
    `;
  }
};
_HvacFusionStatusCard.styles = i$3`
    :host {
      display: block;
      font-family: var(--paper-font-body1_-_font-family, Roboto, sans-serif);
      color: var(--primary-text-color, #e1e7ec);
    }

    ha-card {
      background: var(--card-background-color, var(--ha-card-background, #1e293b));
      border-radius: var(--ha-card-border-radius, 12px);
      box-shadow: var(--ha-card-box-shadow, 0 4px 6px -1px rgba(0, 0, 0, 0.1));
      padding: 16px;
      overflow: hidden;
      box-sizing: border-box;
      border: 1px solid var(--divider-color, rgba(255, 255, 255, 0.08));
    }

    /* Primary Header */
    .header {
      display: flex;
      justify-content: space-between;
      align-items: center;
      margin-bottom: 14px;
      gap: 12px;
      flex-wrap: nowrap;
    }

    .header-left {
      display: flex;
      align-items: center;
      gap: 8px;
      min-width: 0;
      flex: 1 1 auto;
      overflow: hidden;
    }

    .card-title {
      font-size: 1.05rem;
      font-weight: 600;
      color: var(--primary-text-color, #ffffff);
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }

    .preset-chip {
      display: inline-flex;
      align-items: center;
      gap: 4px;
      padding: 3px 8px;
      border-radius: 9999px;
      font-size: 0.75rem;
      font-weight: 600;
      background: rgba(56, 189, 248, 0.15);
      color: #38bdf8;
      border: 1px solid rgba(56, 189, 248, 0.3);
      white-space: nowrap;
      flex-shrink: 0;
    }

    .preset-chip.manual {
      background: rgba(245, 158, 11, 0.15);
      color: #f59e0b;
      border-color: rgba(245, 158, 11, 0.3);
    }

    .rapid-chip {
      display: inline-flex;
      align-items: center;
      gap: 4px;
      padding: 3px 8px;
      border-radius: 9999px;
      font-size: 0.72rem;
      font-weight: 600;
      background: rgba(251, 146, 60, 0.16);
      color: #fb923c;
      border: 1px solid rgba(251, 146, 60, 0.35);
      white-space: nowrap;
      flex-shrink: 0;
    }

    .day-nav {
      display: flex;
      align-items: center;
      background: rgba(255, 255, 255, 0.05);
      border-radius: 8px;
      border: 1px solid var(--divider-color, rgba(255, 255, 255, 0.1));
      overflow: hidden;
      flex-shrink: 0;
    }

    .nav-btn {
      background: none;
      border: none;
      color: var(--secondary-text-color, #9ca3af);
      font-size: 1rem;
      padding: 4px 8px;
      cursor: pointer;
      line-height: 1;
      transition: background 0.15s;
    }

    .nav-btn:hover {
      background: rgba(255, 255, 255, 0.1);
      color: var(--primary-text-color, #ffffff);
    }

    .day-label {
      font-size: 0.8rem;
      font-weight: 600;
      padding: 0 4px;
      min-width: 60px;
      text-align: center;
      color: var(--primary-text-color, #ffffff);
    }

    /* Section 1: Timeline Track */
    .timeline-section {
      margin-bottom: 14px;
    }

    .timeline-track-wrap {
      position: relative;
      height: 38px;
      background: rgba(15, 23, 42, 0.6);
      border-radius: 8px;
      border: 1px solid var(--divider-color, rgba(255, 255, 255, 0.1));
      overflow: hidden;
      box-sizing: border-box;
    }

    .timeline-block {
      position: absolute;
      top: 0;
      bottom: 0;
      overflow: hidden;
      display: flex;
      flex-direction: column;
      justify-content: center;
      padding: 1px;
      box-sizing: border-box;
      cursor: default;
    }

    .dual-band {
      display: flex;
      flex-direction: column;
      height: 100%;
      width: 100%;
      border-radius: 6px;
      overflow: hidden;
      border: 1px solid rgba(255, 255, 255, 0.15);
      box-sizing: border-box;
    }

    .dual-band.side-by-side {
      flex-direction: row;
    }

    .dual-band.side-by-side .band-half {
      font-size: 0.75rem;
    }

    .band-half {
      flex: 1;
      display: flex;
      align-items: center;
      justify-content: center;
      font-size: 0.7rem;
      font-weight: 700;
      line-height: 1;
      overflow: hidden;
    }

    .band-single {
      height: 100%;
      display: flex;
      align-items: center;
      justify-content: center;
      font-size: 0.75rem;
      font-weight: 700;
      border-radius: 6px;
      overflow: hidden;
      border: 1px solid rgba(255, 255, 255, 0.15);
      box-sizing: border-box;
    }

    .band-label {
      white-space: nowrap;
      flex-shrink: 0;
    }

    .now-needle {
      position: absolute;
      top: 0;
      bottom: 0;
      width: 2px;
      background: #ffffff;
      box-shadow: 0 0 6px rgba(255, 255, 255, 0.8), -1px 0 0 rgba(0, 0, 0, 0.8), 1px 0 0 rgba(0, 0, 0, 0.8);
      z-index: 10;
      pointer-events: none;
    }

    .now-needle::after {
      content: '';
      position: absolute;
      top: 0;
      left: 50%;
      transform: translateX(-50%);
      width: 0;
      height: 0;
      border-left: 4px solid transparent;
      border-right: 4px solid transparent;
      border-top: 5px solid #ffffff;
    }

    .time-ticks {
      display: flex;
      justify-content: space-between;
      margin-top: 4px;
      font-size: 0.68rem;
      color: var(--secondary-text-color, #9ca3af);
      padding: 0 2px;
    }

    .overlay-msg {
      position: absolute;
      inset: 0;
      background: rgba(15, 23, 42, 0.85);
      display: flex;
      align-items: center;
      justify-content: center;
      font-size: 0.8rem;
      font-weight: 500;
      color: var(--secondary-text-color, #cbd5e1);
      z-index: 5;
    }

    /* Section 2: Comfort Boost Toolbar */
    .boost-section {
      background: rgba(255, 255, 255, 0.02);
      border-radius: 8px;
      border: 1px solid var(--divider-color, rgba(255, 255, 255, 0.06));
      padding: 10px 12px;
      margin-bottom: 12px;
    }

    .boost-header {
      display: flex;
      justify-content: space-between;
      align-items: baseline;
      margin-bottom: 8px;
    }

    .boost-title {
      font-size: 0.78rem;
      font-weight: 600;
      color: var(--secondary-text-color, #94a3b8);
      display: flex;
      align-items: center;
      gap: 4px;
    }

    .boost-subtitle {
      font-size: 0.72rem;
      color: var(--secondary-text-color, #64748b);
    }

    .boost-controls {
      display: flex;
      align-items: center;
      gap: 6px;
      flex-wrap: nowrap;
      width: 100%;
    }

    .boost-btn {
      display: inline-flex;
      align-items: center;
      justify-content: center;
      gap: 4px;
      padding: 6px 8px;
      border-radius: 8px;
      font-size: 0.78rem;
      font-weight: 600;
      cursor: pointer;
      border: 1px solid transparent;
      transition: all 0.15s ease-in-out;
      white-space: nowrap;
      flex: 1 1 auto;
      min-width: 0;
    }

    .boost-btn-warm {
      background: rgba(239, 68, 68, 0.12);
      color: #f87171;
      border-color: rgba(239, 68, 68, 0.25);
    }

    .boost-btn-warm:hover {
      background: rgba(239, 68, 68, 0.2);
      border-color: #ef4444;
      color: #ffffff;
    }

    .boost-btn-cool {
      background: rgba(56, 189, 248, 0.12);
      color: #38bdf8;
      border-color: rgba(56, 189, 248, 0.25);
    }

    .boost-btn-cool:hover {
      background: rgba(56, 189, 248, 0.2);
      border-color: #38bdf8;
      color: #ffffff;
    }

    .boost-pill {
      display: inline-flex;
      align-items: center;
      gap: 4px;
      padding: 4px 8px;
      border-radius: 9999px;
      font-size: 0.75rem;
      font-weight: 700;
      white-space: nowrap;
      flex-shrink: 0;
      margin-left: auto;
    }

    .boost-pill.warm {
      background: rgba(239, 68, 68, 0.2);
      color: #fca5a5;
      border: 1px solid rgba(239, 68, 68, 0.4);
    }

    .boost-pill.cool {
      background: rgba(56, 189, 248, 0.2);
      color: #7dd3fc;
      border: 1px solid rgba(56, 189, 248, 0.4);
    }

    .boost-cancel-btn {
      background: none;
      border: none;
      color: inherit;
      cursor: pointer;
      font-weight: 700;
      font-size: 0.8rem;
      padding: 0 0 0 2px;
      line-height: 1;
      opacity: 0.8;
      transition: opacity 0.15s;
    }

    .boost-cancel-btn:hover {
      opacity: 1;
    }

    /* Section 3: Expandable Diagnostics */
    .diagnostics-section {
      border-top: 1px solid var(--divider-color, rgba(255, 255, 255, 0.08));
      padding-top: 8px;
    }

    .diagnostics-toggle-btn {
      width: 100%;
      background: none;
      border: none;
      display: flex;
      justify-content: space-between;
      align-items: center;
      padding: 4px 2px;
      font-size: 0.78rem;
      font-weight: 600;
      color: var(--secondary-text-color, #94a3b8);
      cursor: pointer;
      text-align: left;
    }

    .diagnostics-toggle-btn:hover {
      color: var(--primary-text-color, #ffffff);
    }

    .diagnostics-drawer {
      display: flex;
      flex-direction: column;
      gap: 8px;
      padding-top: 8px;
      animation: fadeIn 0.15s ease-in-out;
    }

    @keyframes fadeIn {
      from { opacity: 0; transform: translateY(-4px); }
      to { opacity: 1; transform: translateY(0); }
    }

    .diag-pills {
      display: flex;
      flex-wrap: wrap;
      gap: 6px;
    }

    .diag-pill {
      display: inline-flex;
      align-items: baseline;
      flex-wrap: wrap;
      gap: 4px;
      background: rgba(255, 255, 255, 0.04);
      border: 1px solid rgba(255, 255, 255, 0.08);
      border-radius: 6px;
      padding: 4px 9px;
      font-size: 0.76rem;
      line-height: 1.3;
      max-width: 100%;
      box-sizing: border-box;
    }

    .diag-label {
      color: var(--secondary-text-color, #94a3b8);
      font-weight: 500;
    }

    .diag-value {
      font-weight: 600;
      color: var(--primary-text-color, #f1f5f9);
      word-break: break-word;
    }

    /* Grouped-by-room temperature sensor contributions */
    .sensor-contrib-section {
      margin-top: 2px;
      padding: 8px 10px;
      border-radius: 8px;
      background: rgba(255, 255, 255, 0.025);
      border: 1px solid rgba(255, 255, 255, 0.07);
      display: flex;
      flex-direction: column;
      gap: 6px;
    }

    .sensor-contrib-header {
      display: flex;
      justify-content: space-between;
      align-items: center;
      font-size: 0.7rem;
      font-weight: 600;
      letter-spacing: 0.03em;
      text-transform: uppercase;
      color: var(--secondary-text-color, #94a3b8);
      padding-bottom: 4px;
      border-bottom: 1px solid rgba(255, 255, 255, 0.06);
    }

    .sensor-room-group {
      display: flex;
      flex-direction: column;
      gap: 3px;
    }

    .sensor-room-row {
      display: grid;
      grid-template-columns: minmax(0, 1fr) auto auto minmax(44px, 72px) 38px;
      align-items: center;
      gap: 8px;
      font-size: 0.76rem;
    }

    .sensor-room-name {
      display: flex;
      align-items: center;
      gap: 6px;
      min-width: 0;
      font-weight: 600;
      color: var(--primary-text-color, #f1f5f9);
    }

    .sensor-name-truncate {
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
    }

    .occ-badge {
      font-size: 0.65rem;
      font-weight: 600;
      padding: 1px 5px;
      border-radius: 4px;
      flex-shrink: 0;
      line-height: 1.3;
    }

    .occ-badge.occ {
      background: rgba(56, 189, 248, 0.16);
      color: #7dd3fc;
      border: 1px solid rgba(56, 189, 248, 0.35);
    }

    .occ-badge.empty {
      background: rgba(148, 163, 184, 0.12);
      color: #94a3b8;
      border: 1px solid rgba(148, 163, 184, 0.25);
    }

    .occ-badge.mixed {
      background: rgba(251, 191, 36, 0.16);
      color: #fcd34d;
      border: 1px solid rgba(251, 191, 36, 0.35);
    }

    .occ-badge.neutral {
      background: rgba(255, 255, 255, 0.05);
      color: #94a3b8;
      border: 1px solid rgba(255, 255, 255, 0.1);
    }

    .sensor-temp {
      font-weight: 600;
      color: var(--primary-text-color, #f1f5f9);
      white-space: nowrap;
      font-variant-numeric: tabular-nums;
    }

    .sensor-sigma {
      font-size: 0.7rem;
      color: var(--secondary-text-color, #94a3b8);
      white-space: nowrap;
      font-variant-numeric: tabular-nums;
    }

    .sensor-sigma.degraded {
      color: #fbbf24;
      font-weight: 600;
    }

    .weight-bar-track {
      height: 6px;
      border-radius: 3px;
      background: rgba(255, 255, 255, 0.08);
      overflow: hidden;
    }

    .weight-bar-fill {
      height: 100%;
      border-radius: 3px;
      background: linear-gradient(90deg, #38bdf8, #818cf8);
    }

    .weight-bar-fill.degraded {
      background: linear-gradient(90deg, #f59e0b, #fbbf24);
    }

    .weight-pct {
      text-align: right;
      font-size: 0.72rem;
      font-weight: 600;
      color: var(--primary-text-color, #e2e8f0);
      font-variant-numeric: tabular-nums;
      white-space: nowrap;
    }

    .sensor-subrow {
      display: grid;
      grid-template-columns: minmax(0, 1fr) auto auto 38px;
      align-items: center;
      gap: 8px;
      padding-left: 12px;
      font-size: 0.71rem;
      color: var(--secondary-text-color, #94a3b8);
    }

    .sensor-subrow-name {
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
    }

    .sensor-flag {
      font-size: 0.65rem;
      color: #fbbf24;
      font-weight: 600;
      margin-left: 4px;
    }
  `;
let HvacFusionStatusCard = _HvacFusionStatusCard;
__decorateClass$2([
  n2({ attribute: false })
], HvacFusionStatusCard.prototype, "hass");
__decorateClass$2([
  r()
], HvacFusionStatusCard.prototype, "config");
__decorateClass$2([
  r()
], HvacFusionStatusCard.prototype, "schedules");
__decorateClass$2([
  r()
], HvacFusionStatusCard.prototype, "activeScheduleId");
__decorateClass$2([
  r()
], HvacFusionStatusCard.prototype, "currentPresetMode");
__decorateClass$2([
  r()
], HvacFusionStatusCard.prototype, "isManual");
__decorateClass$2([
  r()
], HvacFusionStatusCard.prototype, "isYamlSchedule");
__decorateClass$2([
  r()
], HvacFusionStatusCard.prototype, "isForeign");
__decorateClass$2([
  r()
], HvacFusionStatusCard.prototype, "scheduleNotFound");
__decorateClass$2([
  r()
], HvacFusionStatusCard.prototype, "blocksByDay");
__decorateClass$2([
  r()
], HvacFusionStatusCard.prototype, "selectedDayIndex");
__decorateClass$2([
  r()
], HvacFusionStatusCard.prototype, "diagnosticsExpanded");
if (!customElements.get("hvac-fusion-status-card")) {
  customElements.define("hvac-fusion-status-card", HvacFusionStatusCard);
}
if (!customElements.get("climate-preset-timeline")) {
  customElements.define(
    "climate-preset-timeline",
    class extends HvacFusionStatusCard {
    }
  );
}
var __defProp$1 = Object.defineProperty;
var __getOwnPropDesc$1 = Object.getOwnPropertyDescriptor;
var __decorateClass$1 = (decorators, target, key, kind) => {
  var result = kind > 1 ? void 0 : kind ? __getOwnPropDesc$1(target, key) : target;
  for (var i2 = decorators.length - 1, decorator; i2 >= 0; i2--)
    if (decorator = decorators[i2])
      result = (kind ? decorator(target, key, result) : decorator(result)) || result;
  if (kind && result) __defProp$1(target, key, result);
  return result;
};
const AVAILABLE_SYSTEM_DIAGNOSTICS = [
  { key: "system_phase", label: "System Phase" },
  { key: "outdoor_temp_source", label: "Outdoor Temperature Sensor & Source" },
  { key: "dispatch_overhead_reason", label: "Dispatch Overhead / Sub-optimal Reason" },
  { key: "break_even_cop", label: "Break-Even COP" },
  { key: "control_enabled", label: "Control Mode (Autonomous / Dry Run)" },
  { key: "heat_pump", label: "Primary Heat Pump ID" },
  { key: "auxiliary_producer", label: "Auxiliary Producer ID" },
  { key: "cumulative_estimated_cost", label: "Cumulative Estimated Cost" }
];
let HvacFusionSystemEditor = class extends i {
  setConfig(config) {
    this.config = { ...config };
  }
  getSensorEntities(filter) {
    var _a2;
    if (!((_a2 = this.hass) == null ? void 0 : _a2.states)) return [];
    return Object.keys(this.hass.states).filter((id) => id.startsWith("sensor.") && (!filter || id.includes(filter))).sort();
  }
  updateConfig(updates) {
    const newConfig = { ...this.config, ...updates };
    this.config = newConfig;
    this.dispatchEvent(
      new CustomEvent("config-changed", {
        detail: { config: newConfig },
        bubbles: true,
        composed: true
      })
    );
  }
  toggleDiagnosticAttr(key, checked) {
    const current = this.config.diagnostic_attributes || DEFAULT_SYSTEM_DIAGNOSTICS;
    const next = checked ? Array.from(/* @__PURE__ */ new Set([...current, key])) : current.filter((k2) => k2 !== key);
    this.updateConfig({ diagnostic_attributes: next });
  }
  render() {
    if (!this.config) return b``;
    const allSensors = this.getSensorEntities();
    const xoverSensors = this.getSensorEntities("economic_crossover_temperature");
    const primarySensors = xoverSensors.length > 0 ? xoverSensors : allSensors;
    const selectedAttrs = this.config.diagnostic_attributes || DEFAULT_SYSTEM_DIAGNOSTICS;
    return b`
      <div class="editor-container">
        <div class="field-group">
          <label class="field-label">Economic Crossover Sensor (Required)</label>
          <select
            class="form-select"
            .value=${this.config.entity || ""}
            @change=${(e2) => this.updateConfig({ entity: e2.target.value })}
          >
            <option value="">-- Select Crossover Sensor --</option>
            ${primarySensors.map(
      (eid) => {
        var _a2, _b;
        return b`
                <option value=${eid} ?selected=${this.config.entity === eid}>
                  ${((_b = (_a2 = this.hass.states[eid]) == null ? void 0 : _a2.attributes) == null ? void 0 : _b.friendly_name) || eid} (${eid})
                </option>
              `;
      }
    )}
          </select>
          <span class="helper-text">
            Sibling cost, savings, and producer sensors are auto-discovered from this entity.
          </span>
        </div>

        <div class="field-group">
          <label class="field-label">Card Title (Optional)</label>
          <input
            type="text"
            class="form-input"
            .value=${this.config.title || ""}
            placeholder="HVAC Fusion"
            @input=${(e2) => this.updateConfig({ title: e2.target.value })}
          />
        </div>

        <div class="section-title">Visible Sections</div>

        <label class="checkbox-row">
          <input
            type="checkbox"
            .checked=${this.config.show_costs !== false}
            @change=${(e2) => this.updateConfig({ show_costs: e2.target.checked })}
          />
          <span>Show Costs & Baseline Savings</span>
        </label>

        <label class="checkbox-row">
          <input
            type="checkbox"
            .checked=${this.config.show_producers !== false}
            @change=${(e2) => this.updateConfig({ show_producers: e2.target.checked })}
          />
          <span>Show Producers</span>
        </label>

        <label class="checkbox-row">
          <input
            type="checkbox"
            .checked=${this.config.show_diagnostics !== false}
            @change=${(e2) => this.updateConfig({ show_diagnostics: e2.target.checked })}
          />
          <span>Show Expandable System Diagnostics Drawer</span>
        </label>

        ${this.config.show_diagnostics !== false ? b`
              <label class="checkbox-row" style="margin-left: 20px;">
                <input
                  type="checkbox"
                  .checked=${Boolean(this.config.diagnostics_expanded_by_default)}
                  @change=${(e2) => this.updateConfig({ diagnostics_expanded_by_default: e2.target.checked })}
                />
                <span>Expanded by default</span>
              </label>

              <div class="section-title">System Diagnostic Attributes</div>
              <div class="attrs-grid">
                ${AVAILABLE_SYSTEM_DIAGNOSTICS.map(
      (attr) => b`
                    <label class="checkbox-row">
                      <input
                        type="checkbox"
                        .checked=${selectedAttrs.includes(attr.key)}
                        @change=${(e2) => this.toggleDiagnosticAttr(attr.key, e2.target.checked)}
                      />
                      <span>${attr.label}</span>
                    </label>
                  `
    )}
              </div>
            ` : ""}
      </div>
    `;
  }
};
HvacFusionSystemEditor.styles = i$3`
    .editor-container {
      display: flex;
      flex-direction: column;
      gap: 14px;
      padding: 8px 0;
      color: var(--primary-text-color, #ffffff);
      font-family: inherit;
    }

    .field-group {
      display: flex;
      flex-direction: column;
      gap: 4px;
    }

    .field-label {
      font-size: 0.85rem;
      font-weight: 600;
      color: var(--secondary-text-color, #94a3b8);
    }

    .form-input,
    .form-select {
      width: 100%;
      padding: 8px 10px;
      border-radius: 6px;
      border: 1px solid var(--divider-color, rgba(255, 255, 255, 0.2));
      background: var(--card-background-color, #1e293b);
      color: var(--primary-text-color, #f8fafc);
      font-size: 0.9rem;
      box-sizing: border-box;
      color-scheme: dark;
    }

    .form-select option {
      background: var(--card-background-color, #1e293b);
      color: var(--primary-text-color, #f8fafc);
    }

    .checkbox-row {
      display: flex;
      align-items: center;
      gap: 8px;
      font-size: 0.88rem;
      cursor: pointer;
    }

    .section-title {
      font-size: 0.8rem;
      font-weight: 700;
      color: var(--secondary-text-color, #94a3b8);
      border-bottom: 1px solid var(--divider-color, rgba(255, 255, 255, 0.1));
      padding-bottom: 4px;
      margin-top: 4px;
    }

    .attrs-grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(190px, 1fr));
      gap: 8px;
      padding-top: 4px;
    }

    .helper-text {
      font-size: 0.76rem;
      color: var(--secondary-text-color, #94a3b8);
    }
  `;
__decorateClass$1([
  n2({ attribute: false })
], HvacFusionSystemEditor.prototype, "hass", 2);
__decorateClass$1([
  r()
], HvacFusionSystemEditor.prototype, "config", 2);
HvacFusionSystemEditor = __decorateClass$1([
  t("hvac-fusion-system-card-editor")
], HvacFusionSystemEditor);
if (!customElements.get("hvac-fusion-system-card-editor")) {
  customElements.define("hvac-fusion-system-card-editor", HvacFusionSystemEditor);
}
var __defProp = Object.defineProperty;
var __getOwnPropDesc = Object.getOwnPropertyDescriptor;
var __decorateClass = (decorators, target, key, kind) => {
  var result = kind > 1 ? void 0 : kind ? __getOwnPropDesc(target, key) : target;
  for (var i2 = decorators.length - 1, decorator; i2 >= 0; i2--)
    if (decorator = decorators[i2])
      result = (kind ? decorator(target, key, result) : decorator(result)) || result;
  if (kind && result) __defProp(target, key, result);
  return result;
};
let HvacFusionSystemCard = class extends i {
  constructor() {
    super(...arguments);
    this.diagnosticsExpanded = false;
  }
  static getConfigElement() {
    return document.createElement("hvac-fusion-system-card-editor");
  }
  static getStubConfig() {
    return {
      type: "custom:hvac-fusion-system-card",
      entity: "sensor.hvac_fusion_economic_crossover_temperature",
      show_costs: true,
      show_producers: true,
      show_diagnostics: true,
      diagnostics_expanded_by_default: false,
      diagnostic_attributes: [...DEFAULT_SYSTEM_DIAGNOSTICS]
    };
  }
  setConfig(config) {
    if (!config.entity) {
      throw new Error("Please specify the primary economic crossover sensor entity");
    }
    this.config = {
      show_costs: true,
      show_producers: true,
      show_diagnostics: true,
      ...config
    };
    this.diagnosticsExpanded = Boolean(config.diagnostics_expanded_by_default);
  }
  getCardSize() {
    var _a2, _b, _c;
    let size = 2;
    if (((_a2 = this.config) == null ? void 0 : _a2.show_costs) !== false) size += 2;
    if (((_b = this.config) == null ? void 0 : _b.show_producers) !== false) size += 1;
    if (((_c = this.config) == null ? void 0 : _c.show_diagnostics) !== false && this.diagnosticsExpanded) size += 2;
    return size;
  }
  resolvePrimaryEntity() {
    var _a2, _b;
    const configured = ((_a2 = this.config) == null ? void 0 : _a2.entity) || "";
    const states = ((_b = this.hass) == null ? void 0 : _b.states) || {};
    if (configured && states[configured]) {
      return configured;
    }
    const discovered = Object.keys(states).find((id) => {
      var _a3, _b2;
      if (!id.startsWith("sensor.")) return false;
      return ((_b2 = (_a3 = states[id]) == null ? void 0 : _a3.attributes) == null ? void 0 : _b2.break_even_cop) !== void 0 || id.endsWith("_economic_crossover_temperature");
    });
    return discovered || configured;
  }
  getCoordPrefix() {
    const entity = this.resolvePrimaryEntity();
    const suffix = "_economic_crossover_temperature";
    if (entity.endsWith(suffix)) {
      return entity.slice(0, -suffix.length);
    }
    const lastUnderscore = entity.lastIndexOf("_");
    return lastUnderscore > 0 ? entity.slice(0, lastUnderscore) : entity;
  }
  getCostRateState() {
    var _a2, _b;
    const states = ((_a2 = this.hass) == null ? void 0 : _a2.states) || {};
    if (((_b = this.config) == null ? void 0 : _b.cost_rate_entity) && states[this.config.cost_rate_entity]) {
      return states[this.config.cost_rate_entity];
    }
    const byPrefix = `${this.getCoordPrefix()}_estimated_heating_cost_rate`;
    if (states[byPrefix]) {
      return states[byPrefix];
    }
    const fallback = Object.keys(states).find(
      (id) => id.startsWith("sensor.") && id.endsWith("_estimated_heating_cost_rate")
    );
    return fallback ? states[fallback] : null;
  }
  getSavingsState() {
    var _a2, _b;
    const states = ((_a2 = this.hass) == null ? void 0 : _a2.states) || {};
    if (((_b = this.config) == null ? void 0 : _b.savings_entity) && states[this.config.savings_entity]) {
      return states[this.config.savings_entity];
    }
    const byPrefix = `${this.getCoordPrefix()}_estimated_savings_vs_fossil_fuel`;
    if (states[byPrefix]) {
      return states[byPrefix];
    }
    const fallback = Object.keys(states).find(
      (id) => id.startsWith("sensor.") && id.endsWith("_estimated_savings_vs_fossil_fuel")
    );
    return fallback ? states[fallback] : null;
  }
  getProducerStates() {
    var _a2, _b;
    const explicit = (_a2 = this.config) == null ? void 0 : _a2.producer_entities;
    if (Array.isArray(explicit) && explicit.length > 0) {
      return explicit.map((entityId) => {
        var _a3, _b2;
        return { entityId, stateObj: (_b2 = (_a3 = this.hass) == null ? void 0 : _a3.states) == null ? void 0 : _b2[entityId] };
      }).filter((item) => Boolean(item.stateObj));
    }
    const prefix = `${this.getCoordPrefix()}_`;
    const states = ((_b = this.hass) == null ? void 0 : _b.states) || {};
    const results = [];
    for (const [entityId, stateObj] of Object.entries(states)) {
      if (!entityId.startsWith(prefix)) continue;
      const attrs = (stateObj == null ? void 0 : stateObj.attributes) || {};
      const isProducer = attrs.current_cop !== void 0 || attrs.fuel_type !== void 0 || attrs.nominal_capacity_btu !== void 0;
      if (isProducer) {
        results.push({ entityId, stateObj });
      }
    }
    return results;
  }
  parseFiniteNumber(val) {
    if (val === null || val === void 0 || val === "" || typeof val === "boolean") {
      return null;
    }
    const num = Number(val);
    return Number.isFinite(num) ? num : null;
  }
  formatCurrency(val, decimals = 2) {
    const num = this.parseFiniteNumber(val);
    if (num === null) {
      return "—";
    }
    const abs = Math.abs(num).toFixed(decimals);
    return num < 0 ? `-$${abs}` : `$${abs}`;
  }
  formatRate(val) {
    const num = this.parseFiniteNumber(val);
    if (num === null) {
      return "—";
    }
    const sign = num < 0 ? "-" : "";
    const absNum = Math.abs(num);
    if (absNum > 0 && absNum < 0.1) {
      const fixed = absNum.toFixed(3);
      const main = fixed.slice(0, -1);
      const tenth = fixed.slice(-1);
      return b`${sign}$${main}<sup class="rate-tenth">${tenth}</sup>/h`;
    }
    return `${sign}$${absNum.toFixed(2)}/h`;
  }
  shouldShowAttribute(attrKey) {
    const list = this.config.diagnostic_attributes || DEFAULT_SYSTEM_DIAGNOSTICS;
    return list.includes(attrKey);
  }
  renderProducerCard(entityId, stateObj) {
    const attrs = stateObj.attributes || {};
    const rawName = attrs.friendly_name || entityId.split(".").pop() || entityId;
    const stateStr = String(stateObj.state || "unknown").toLowerCase();
    const stateLabel = stateStr.replace(/_/g, " ").replace(/\b\w/g, (c2) => c2.toUpperCase());
    let stateClass = "state-idle";
    let icon = "⏸️";
    if (stateStr === ProducerState.HEATING) {
      stateClass = "state-heating";
      icon = "🔥";
    } else if (stateStr === ProducerState.COOLING) {
      stateClass = "state-cooling";
      icon = "❄️";
    } else if (stateStr === ProducerState.LOCKED_OUT) {
      stateClass = "state-locked";
      icon = "🔒";
    }
    const isHeatPump = attrs.producer_type === ProducerType.INVERTER_HEAT_PUMP || attrs.current_cop !== void 0;
    const parts = [];
    if (isHeatPump) {
      const copNum = this.parseFiniteNumber(attrs.current_cop);
      if (copNum !== null) {
        parts.push(`COP ${copNum.toFixed(2)}`);
      } else if (stateStr === ProducerState.LOCKED_OUT) {
        parts.push("Low-ambient lockout");
      }
      if (attrs.mode_lock) {
        parts.push(`Mode: ${attrs.mode_lock}`);
      }
    } else {
      const supplyNum = this.parseFiniteNumber(attrs.estimated_supply_temp_f);
      const returnNum = this.parseFiniteNumber(attrs.estimated_return_temp_f);
      if (supplyNum !== null && returnNum !== null) {
        parts.push(`${Math.round(supplyNum)}° → ${Math.round(returnNum)}°F`);
      } else if (supplyNum !== null) {
        parts.push(`Supply ${Math.round(supplyNum)}°F`);
      } else if (returnNum !== null) {
        parts.push(`Return ${returnNum.toFixed(1)}°F`);
      }
      const effNum = this.parseFiniteNumber(attrs.estimated_efficiency);
      const afueNum = this.parseFiniteNumber(attrs.rated_afue);
      if (effNum !== null) {
        parts.push(`${Math.round(effNum * 100)}%`);
      } else if (afueNum !== null) {
        parts.push(`AFUE ${Math.round(afueNum * 100)}%`);
      }
      if (attrs.condensing_state) {
        parts.push(String(attrs.condensing_state).replace(/_/g, " "));
      }
      const callMins = this.parseFiniteNumber(attrs.boiler_call_minutes);
      if (stateStr === ProducerState.HEATING && callMins !== null && callMins >= 1) {
        parts.push(`${Math.round(callMins)}m`);
      }
    }
    const subText = parts.length > 0 ? parts.join(" • ") : "Standby";
    const isIdleBoiler = stateStr === ProducerState.IDLE && !isHeatPump;
    const titleDetail = isIdleBoiler && parts.length > 0 ? `${rawName}: ${stateLabel} (Projected next call: ${subText})` : `${rawName}: ${stateLabel} (${subText})`;
    return b`
      <div class="producer-pill" title="${titleDetail}">
        <div class="producer-top">
          <span class="producer-name">${icon} ${rawName}</span>
          <span class="producer-state ${stateClass}">${stateLabel}</span>
        </div>
        <div class="producer-sub ${isIdleBoiler ? "idle-muted" : ""}">${subText}</div>
      </div>
    `;
  }
  renderDiagnosticPills(xoverAttrs, rateAttrs, savingsAttrs) {
    var _a2, _b, _c, _d;
    const pills = [];
    const pill = (label, value, color, tooltip) => b`
      <div class="diag-pill" title="${tooltip || `${label}: ${value}`}">
        <span class="diag-label">${label}:</span>
        <span class="diag-value" style="${color ? `color: ${color};` : ""}">${value}</span>
      </div>
    `;
    if (this.shouldShowAttribute("system_phase")) {
      const rawPhase = xoverAttrs.system_phase || "unknown";
      const label = String(rawPhase).replace(/_/g, " ").replace(/\b\w/g, (c2) => c2.toUpperCase());
      pills.push(pill("System Phase", label));
    }
    if (this.shouldShowAttribute("outdoor_temp_source")) {
      const rawSrc = String(xoverAttrs.outdoor_temp_source || "").toLowerCase();
      const entityId = xoverAttrs.outdoor_temp_entity ? String(xoverAttrs.outdoor_temp_entity) : "";
      const ageMins = this.parseFiniteNumber(xoverAttrs.outdoor_temp_age_minutes);
      const entityName = entityId ? String(((_d = (_c = (_b = (_a2 = this.hass) == null ? void 0 : _a2.states) == null ? void 0 : _b[entityId]) == null ? void 0 : _c.attributes) == null ? void 0 : _d.friendly_name) || entityId) : "";
      if (rawSrc === "unavailable" || !entityId && xoverAttrs.outdoor_temp === null) {
        pills.push(
          pill(
            "Outdoor Sensor",
            "Unavailable",
            "#f87171",
            "All configured outdoor temperature sources are unavailable"
          )
        );
      } else if (rawSrc) {
        const srcLabel = rawSrc === "primary" ? "Primary" : rawSrc === "fallback" ? "Fallback" : rawSrc === "cached" ? ageMins !== null ? `Cached, ${Math.round(ageMins)}m` : "Cached" : rawSrc;
        const displayVal = entityName ? `${entityName} (${srcLabel})` : srcLabel;
        const color = rawSrc === "primary" ? void 0 : "#fbbf24";
        const tip = entityId ? `Active outdoor temperature entity: ${entityId} (${srcLabel})` : `Outdoor temperature source: ${srcLabel}`;
        pills.push(pill("Outdoor Sensor", displayVal, color, tip));
      }
    }
    if (this.shouldShowAttribute("dispatch_overhead_reason")) {
      const reason = rateAttrs.dispatch_overhead_reason;
      const overhead = this.parseFiniteNumber(rateAttrs.comfort_overhead_cost_per_hr) ?? 0;
      if (reason) {
        const suffix = overhead >= 5e-4 ? ` (+$${overhead.toFixed(overhead < 0.01 ? 3 : 2)}/h)` : "";
        pills.push(pill("Dispatch Overhead", `${String(reason)}${suffix}`, "#fbbf24"));
      } else if (rateAttrs.dispatch_status === DispatchEfficiencyStatus.OPTIMIZED) {
        pills.push(pill("Dispatch Overhead", "None (Optimal)", "#34d399"));
      }
    }
    if (this.shouldShowAttribute("break_even_cop")) {
      const cop = xoverAttrs.break_even_cop;
      pills.push(
        pill("Break-Even COP", typeof cop === "number" ? cop.toFixed(2) : "N/A")
      );
    }
    if (this.shouldShowAttribute("control_enabled")) {
      const ctrl = xoverAttrs.control_enabled;
      const advisoryOnly = xoverAttrs.advisory_only === true;
      const label = ctrl === false ? "Dry Run" : advisoryOnly ? "Advisory" : ctrl === true ? "Enabled" : "Unknown";
      const color = ctrl === false ? "#fbbf24" : advisoryOnly ? "#a5b4fc" : ctrl === true ? "#34d399" : "#94a3b8";
      pills.push(pill("Control", label, color));
    }
    if (this.shouldShowAttribute("heat_pump") && xoverAttrs.heat_pump) {
      pills.push(pill("Heat Pump", String(xoverAttrs.heat_pump)));
    }
    if (this.shouldShowAttribute("auxiliary_producer") && xoverAttrs.auxiliary_producer) {
      pills.push(pill("Auxiliary", String(xoverAttrs.auxiliary_producer)));
    }
    if (this.shouldShowAttribute("cumulative_estimated_cost")) {
      const cum = savingsAttrs.cumulative_estimated_cost ?? rateAttrs.cumulative_estimated_cost;
      if (cum !== void 0 && cum !== null) {
        pills.push(pill("Cumulative Cost", this.formatCurrency(cum, 2)));
      }
    }
    return pills;
  }
  render() {
    var _a2, _b, _c, _d, _e;
    if (!((_a2 = this.config) == null ? void 0 : _a2.entity) || !this.hass) {
      return b`
        <ha-card>
          <div style="padding: 16px; color: #f87171;">
            Please configure an HVAC Fusion economic crossover sensor entity.
          </div>
        </ha-card>
      `;
    }
    const primaryEntityId = this.resolvePrimaryEntity();
    const xoverState = this.hass.states[primaryEntityId];
    const xoverAttrs = (xoverState == null ? void 0 : xoverState.attributes) || {};
    const title = this.config.title || "HVAC Fusion";
    const advisoryOnly = xoverAttrs.advisory_only === true;
    const ctrl = xoverAttrs.control_enabled;
    const controlBadgeText = ctrl === false ? "Dry Run" : advisoryOnly ? "Advisory" : ctrl === true ? "Autonomous" : "Unknown";
    const controlBadgeClass = ctrl === false ? "badge-dry" : advisoryOnly ? "badge-advisory" : ctrl === true ? "badge-auto" : "badge-load";
    const xoverTemp = this.parseFiniteNumber(xoverState == null ? void 0 : xoverState.state);
    const xoverText = xoverTemp !== null ? `${xoverTemp.toFixed(1)} °F` : "N/A";
    const copStarVal = this.parseFiniteNumber(xoverAttrs.break_even_cop);
    const copStar = copStarVal !== null ? ` (COP* ${copStarVal.toFixed(2)})` : "";
    const outdoorTempVal = this.parseFiniteNumber(xoverAttrs.outdoor_temp);
    const outdoorSrc = String(xoverAttrs.outdoor_temp_source || "").toLowerCase();
    const outdoorEntity = xoverAttrs.outdoor_temp_entity ? String(xoverAttrs.outdoor_temp_entity) : "";
    const outdoorAge = this.parseFiniteNumber(xoverAttrs.outdoor_temp_age_minutes);
    const showOutdoorPill = outdoorTempVal !== null || outdoorSrc === "unavailable";
    let outdoorBadgeClass = "badge-outdoor";
    let outdoorBadgeText = "";
    let outdoorTooltip = "";
    if (outdoorTempVal !== null) {
      const tempStr = `${outdoorTempVal.toFixed(1)} °F`;
      if (outdoorSrc === "fallback") {
        outdoorBadgeClass = "badge-outdoor-warn";
        outdoorBadgeText = `⚠️ Outside: ${tempStr} (Fallback)`;
      } else if (outdoorSrc === "cached") {
        outdoorBadgeClass = "badge-outdoor-warn";
        outdoorBadgeText = `⚠️ Outside: ${tempStr} (Cached)`;
      } else {
        outdoorBadgeText = `🌡️ Outside: ${tempStr}`;
      }
      const entityLabel = outdoorEntity ? String(((_e = (_d = (_c = (_b = this.hass) == null ? void 0 : _b.states) == null ? void 0 : _c[outdoorEntity]) == null ? void 0 : _d.attributes) == null ? void 0 : _e.friendly_name) || outdoorEntity) : "";
      const agePart = outdoorAge !== null && outdoorSrc === "cached" ? ` · ${Math.round(outdoorAge)}m old` : "";
      outdoorTooltip = entityLabel ? `Outdoor Temperature: ${tempStr} via ${entityLabel} (${outdoorSrc || "primary"}${agePart})` : `Outdoor Temperature: ${tempStr}`;
    } else if (outdoorSrc === "unavailable") {
      outdoorBadgeClass = "badge-outdoor-error";
      outdoorBadgeText = "⚠️ Outside: Unavailable";
      outdoorTooltip = "All configured outdoor temperature sources are unavailable (fail-safe mode)";
    }
    const rateState = this.getCostRateState();
    const rateAttrs = (rateState == null ? void 0 : rateState.attributes) || {};
    const savingsState = this.getSavingsState();
    const savingsAttrs = (savingsState == null ? void 0 : savingsState.attributes) || {};
    const hasCostData = Boolean(rateState || savingsState);
    const heatLossBtu = this.parseFiniteNumber(rateAttrs.total_heat_loss_btu_per_hr);
    const producers = this.config.show_producers !== false ? this.getProducerStates() : [];
    const fossilSavedHr = rateAttrs.savings_vs_fossil_fuel_per_hr ?? savingsAttrs.savings_vs_fossil_fuel_per_hr;
    const hpSavedHr = rateAttrs.savings_vs_heat_pump_per_hr ?? savingsAttrs.savings_vs_heat_pump_per_hr;
    const fossilNum = this.parseFiniteNumber(fossilSavedHr);
    const hpNum = this.parseFiniteNumber(hpSavedHr);
    const rateValNum = this.parseFiniteNumber(rateState == null ? void 0 : rateState.state);
    const dispatchStatus = String(
      rateAttrs.dispatch_status || DispatchEfficiencyStatus.OPTIMIZED
    ).toLowerCase();
    const overheadHr = this.parseFiniteNumber(rateAttrs.comfort_overhead_cost_per_hr) ?? 0;
    const hasOverhead = overheadHr >= 5e-4;
    const overheadText = hasOverhead ? ` (+$${overheadHr.toFixed(overheadHr < 0.01 ? 3 : 2)}/h)` : "";
    let rateSubLabel = rateValNum !== null ? "Optimized" : "—";
    let rateSubClass = "";
    if (rateValNum !== null) {
      if (dispatchStatus === DispatchEfficiencyStatus.RAPID_RECOVERY) {
        rateSubLabel = `Rapid Recovery${overheadText}`;
        rateSubClass = "status-rapid";
      } else if (dispatchStatus === DispatchEfficiencyStatus.SUBOPTIMAL) {
        rateSubLabel = `Sub-optimal${overheadText}`;
        rateSubClass = "status-suboptimal";
      }
    }
    const optimalRateVal = rateAttrs.optimal_cost_per_hr ?? (rateState == null ? void 0 : rateState.state);
    const optimalPillLabel = hasOverhead ? "Optimal:" : "Optimized:";
    const formatSavingsPct = (savedVal, baselineVal) => {
      const saved = this.parseFiniteNumber(savedVal);
      const base = this.parseFiniteNumber(baselineVal);
      if (saved === null || base === null || base <= 0) {
        return "—";
      }
      const pct = saved / base * 100;
      if (Math.abs(pct) < 0.5) return "Even";
      return pct > 0 ? `${Math.round(pct)}% cheaper` : `${Math.round(Math.abs(pct))}% more`;
    };
    return b`
      <ha-card>
        <!-- Header -->
        <div class="header">
          <div class="title-group">
            <h2 class="card-title">${title}</h2>
            <span class="status-badge ${controlBadgeClass}">
              ${controlBadgeText}
            </span>
          </div>

          <div class="header-pills">
            ${showOutdoorPill ? b`
                  <span class="status-badge ${outdoorBadgeClass}" title="${outdoorTooltip}">
                    ${outdoorBadgeText}
                  </span>
                ` : ""}
            <span class="status-badge badge-xover" title="Economic Crossover Temperature & Break-Even COP">
              ⚖️ Crossover: ${xoverText}${copStar}
            </span>
            ${typeof heatLossBtu === "number" ? b`
                  <span class="status-badge badge-load" title="Estimated Space Envelope Heat Loss">
                    🔥 Load: ${Math.round(heatLossBtu).toLocaleString()} BTU/h
                  </span>
                ` : ""}
          </div>
        </div>

        <!-- Section 1: Costs & Savings -->
        ${this.config.show_costs !== false && hasCostData ? b`
              <div class="section-box">
                <div class="section-heading">Costs & Savings</div>
                <div class="kpi-grid">
                  <div class="kpi-tile">
                    <div class="kpi-label">Current Rate</div>
                    <div class="kpi-value">${this.formatRate(rateState == null ? void 0 : rateState.state)}</div>
                    <div class="kpi-sub ${rateSubClass}">${rateSubLabel}</div>
                  </div>
                  <div class="kpi-tile">
                    <div class="kpi-label">Saving vs Fossil Fuel</div>
                    <div class="kpi-value ${fossilNum !== null ? fossilNum > 0 ? "positive" : fossilNum < 0 ? "negative" : "" : ""}">
                      ${this.formatRate(fossilSavedHr)}
                    </div>
                    <div class="kpi-sub">${formatSavingsPct(fossilSavedHr, rateAttrs.fossil_fuel_baseline_cost_per_hr)}</div>
                  </div>
                  <div class="kpi-tile">
                    <div class="kpi-label">Saving vs Heat Pump</div>
                    <div class="kpi-value ${hpNum !== null ? hpNum > 0 ? "positive" : hpNum < 0 ? "negative" : "" : ""}">
                      ${this.formatRate(hpSavedHr)}
                    </div>
                    <div class="kpi-sub">${formatSavingsPct(hpSavedHr, rateAttrs.heat_pump_baseline_cost_per_hr)}</div>
                  </div>
                </div>
                <div class="baseline-pills">
                  <div class="diag-pill">
                    <span class="diag-label">${optimalPillLabel}</span>
                    <span class="diag-value">${this.formatRate(optimalRateVal)}</span>
                  </div>
                  <div class="diag-pill">
                    <span class="diag-label">Fossil Fuel:</span>
                    <span class="diag-value">${this.formatRate(rateAttrs.fossil_fuel_baseline_cost_per_hr)}</span>
                  </div>
                  <div class="diag-pill">
                    <span class="diag-label">Heat Pump:</span>
                    <span class="diag-value">${this.formatRate(rateAttrs.heat_pump_baseline_cost_per_hr)}</span>
                  </div>
                </div>
              </div>
            ` : ""}

        <!-- Section 2: Producers -->
        ${this.config.show_producers !== false && producers.length > 0 ? b`
              <div class="section-box">
                <div class="section-heading">Producers</div>
                <div class="producer-grid">
                  ${producers.map((p2) => this.renderProducerCard(p2.entityId, p2.stateObj))}
                </div>
              </div>
            ` : ""}

        <!-- Section 3: Expandable System Details & Diagnostics -->
        ${this.config.show_diagnostics !== false ? b`
              <div class="diagnostics-section">
                <button
                  class="diagnostics-toggle-btn"
                  @click=${() => this.diagnosticsExpanded = !this.diagnosticsExpanded}
                >
                  <span>ℹ️ System Details & Diagnostics</span>
                  <span>${this.diagnosticsExpanded ? "▲ Hide" : "▼ Show"}</span>
                </button>

                ${this.diagnosticsExpanded ? b`
                      <div class="diagnostics-drawer">
                        <div class="diag-pills">
                          ${this.renderDiagnosticPills(xoverAttrs, rateAttrs, savingsAttrs)}
                        </div>
                      </div>
                    ` : ""}
              </div>
            ` : ""}
      </ha-card>
    `;
  }
};
HvacFusionSystemCard.styles = i$3`
    :host {
      display: block;
    }

    ha-card {
      padding: 16px;
      border-radius: var(--ha-card-border-radius, 12px);
      background: var(--ha-card-background, var(--card-background-color, #1e293b));
      color: var(--primary-text-color, #f8fafc);
      font-family: var(--paper-font-body1_-_font-family, system-ui, -apple-system, sans-serif);
    }

    /* Header */
    .header {
      display: flex;
      justify-content: space-between;
      align-items: center;
      flex-wrap: wrap;
      gap: 8px;
      margin-bottom: 14px;
    }

    .title-group {
      display: flex;
      align-items: center;
      gap: 8px;
      min-width: 0;
    }

    .card-title {
      font-size: 1.05rem;
      font-weight: 700;
      margin: 0;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }

    .header-pills {
      display: flex;
      align-items: center;
      flex-wrap: wrap;
      gap: 6px;
    }

    .status-badge {
      display: inline-flex;
      align-items: center;
      gap: 4px;
      padding: 3px 9px;
      border-radius: 999px;
      font-size: 0.74rem;
      font-weight: 600;
      white-space: nowrap;
    }

    .badge-auto {
      background: rgba(52, 211, 153, 0.14);
      color: #34d399;
      border: 1px solid rgba(52, 211, 153, 0.35);
    }

    .badge-dry {
      background: rgba(251, 191, 36, 0.14);
      color: #fbbf24;
      border: 1px solid rgba(251, 191, 36, 0.35);
    }

    .badge-advisory {
      background: rgba(129, 140, 248, 0.14);
      color: #a5b4fc;
      border: 1px solid rgba(129, 140, 248, 0.35);
    }

    .badge-xover {
      background: rgba(56, 189, 248, 0.14);
      color: #7dd3fc;
      border: 1px solid rgba(56, 189, 248, 0.32);
    }

    .badge-load {
      background: rgba(255, 255, 255, 0.06);
      color: var(--primary-text-color, #e2e8f0);
      border: 1px solid rgba(255, 255, 255, 0.12);
    }

    .badge-outdoor {
      background: rgba(255, 255, 255, 0.06);
      color: var(--primary-text-color, #e2e8f0);
      border: 1px solid rgba(255, 255, 255, 0.12);
    }

    .badge-outdoor-warn {
      background: rgba(251, 191, 36, 0.14);
      color: #fbbf24;
      border: 1px solid rgba(251, 191, 36, 0.35);
    }

    .badge-outdoor-error {
      background: rgba(248, 113, 113, 0.14);
      color: #f87171;
      border: 1px solid rgba(248, 113, 113, 0.38);
    }

    /* Section Containers */
    .section-box {
      background: rgba(255, 255, 255, 0.03);
      border: 1px solid var(--divider-color, rgba(255, 255, 255, 0.08));
      border-radius: 10px;
      padding: 10px 12px;
      margin-bottom: 12px;
    }

    .section-heading {
      font-size: 0.78rem;
      font-weight: 700;
      color: var(--secondary-text-color, #94a3b8);
      margin-bottom: 8px;
    }

    /* Section 1: Costs & Savings */
    .kpi-grid {
      display: grid;
      grid-template-columns: repeat(3, minmax(0, 1fr));
      gap: 8px;
      margin-bottom: 8px;
    }

    @media (max-width: 520px) {
      .kpi-grid {
        grid-template-columns: 1fr;
      }
    }

    .kpi-tile {
      display: grid;
      grid-template-rows: 1fr auto auto;
      align-items: center;
      background: rgba(15, 23, 42, 0.45);
      border: 1px solid rgba(255, 255, 255, 0.06);
      border-radius: 8px;
      padding: 8px 10px;
      text-align: center;
    }

    .kpi-label {
      font-size: 0.7rem;
      font-weight: 600;
      color: var(--secondary-text-color, #94a3b8);
      margin-bottom: 2px;
    }

    .kpi-value {
      font-size: 1.25rem;
      font-weight: 700;
      line-height: 1.2;
      color: var(--primary-text-color, #f8fafc);
    }

    .kpi-value.positive {
      color: #34d399;
    }

    .kpi-value.negative {
      color: #f87171;
    }

    .rate-tenth {
      font-size: 0.65em;
      vertical-align: 0.32em;
      line-height: 0;
      margin-left: 0.5px;
      opacity: 0.9;
    }

    .kpi-sub {
      font-size: 0.7rem;
      color: var(--secondary-text-color, #94a3b8);
      margin-top: 2px;
    }

    .kpi-sub.status-rapid {
      color: #fb923c;
      font-weight: 600;
    }

    .kpi-sub.status-suboptimal {
      color: #fbbf24;
      font-weight: 600;
    }

    .baseline-pills {
      display: grid;
      grid-template-columns: repeat(3, minmax(0, 1fr));
      gap: 8px;
    }

    .baseline-pills .diag-pill {
      justify-content: center;
    }

    @media (max-width: 520px) {
      .baseline-pills {
        grid-template-columns: 1fr;
      }
    }

    /* Section 2: Producers (3-across 2-line pills) */
    .producer-grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
      gap: 8px;
    }

    .producer-pill {
      background: rgba(15, 23, 42, 0.45);
      border: 1px solid rgba(255, 255, 255, 0.07);
      border-radius: 8px;
      padding: 6px 10px;
      min-width: 0;
    }

    .producer-top {
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 6px;
      font-size: 0.78rem;
      font-weight: 600;
      margin-bottom: 2px;
    }

    .producer-name {
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }

    .producer-state {
      font-size: 0.72rem;
      font-weight: 700;
      white-space: nowrap;
    }

    .state-heating {
      color: #fb923c;
    }

    .state-cooling {
      color: #38bdf8;
    }

    .state-idle {
      color: #94a3b8;
    }

    .state-locked {
      color: #f87171;
    }

    .producer-sub {
      font-size: 0.7rem;
      color: var(--secondary-text-color, #94a3b8);
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }

    .producer-sub.idle-muted {
      opacity: 0.58;
    }

    /* Section 3: Diagnostics Pills */
    .diagnostics-section {
      border-top: 1px solid var(--divider-color, rgba(255, 255, 255, 0.08));
      padding-top: 8px;
    }

    .diagnostics-toggle-btn {
      width: 100%;
      background: none;
      border: none;
      display: flex;
      justify-content: space-between;
      align-items: center;
      padding: 4px 2px;
      font-size: 0.78rem;
      font-weight: 600;
      color: var(--secondary-text-color, #94a3b8);
      cursor: pointer;
      text-align: left;
    }

    .diagnostics-toggle-btn:hover {
      color: var(--primary-text-color, #ffffff);
    }

    .diagnostics-drawer {
      padding-top: 8px;
      animation: fadeIn 0.15s ease-in-out;
    }

    @keyframes fadeIn {
      from { opacity: 0; transform: translateY(-4px); }
      to { opacity: 1; transform: translateY(0); }
    }

    .diag-pills {
      display: flex;
      flex-wrap: wrap;
      gap: 6px;
    }

    .diag-pill {
      display: inline-flex;
      align-items: baseline;
      flex-wrap: wrap;
      gap: 4px;
      background: rgba(255, 255, 255, 0.04);
      border: 1px solid rgba(255, 255, 255, 0.08);
      border-radius: 6px;
      padding: 4px 9px;
      font-size: 0.76rem;
      line-height: 1.3;
      max-width: 100%;
      box-sizing: border-box;
    }

    .diag-label {
      color: var(--secondary-text-color, #94a3b8);
      font-weight: 500;
    }

    .diag-value {
      font-weight: 600;
      color: var(--primary-text-color, #f1f5f9);
      word-break: break-word;
    }
  `;
__decorateClass([
  n2({ attribute: false })
], HvacFusionSystemCard.prototype, "hass", 2);
__decorateClass([
  n2({ attribute: false })
], HvacFusionSystemCard.prototype, "config", 2);
__decorateClass([
  r()
], HvacFusionSystemCard.prototype, "diagnosticsExpanded", 2);
HvacFusionSystemCard = __decorateClass([
  t("hvac-fusion-system-card")
], HvacFusionSystemCard);
if (!customElements.get("hvac-fusion-system-card")) {
  customElements.define("hvac-fusion-system-card", HvacFusionSystemCard);
}
window.customCards = window.customCards || [];
window.customCards.push({
  type: "hvac-fusion-status-card",
  name: "HVAC Fusion Status Card",
  description: "Unified space status card with 24-hour preset schedule, temporary comfort bump, and room diagnostics.",
  preview: true,
  getEntitySuggestion: (hass, entityId) => {
    var _a2, _b;
    const state = (_a2 = hass == null ? void 0 : hass.states) == null ? void 0 : _a2[entityId];
    if (!entityId.startsWith("climate.") || ((_b = state == null ? void 0 : state.attributes) == null ? void 0 : _b.current_boost) === void 0) {
      return null;
    }
    return {
      config: {
        type: "custom:hvac-fusion-status-card",
        entity: entityId
      }
    };
  }
});
window.customCards.push({
  type: "hvac-fusion-space-stack",
  name: "HVAC Fusion Space Stack (Tile + Status)",
  description: "Pre-configured 2-card vertical stack: Native Tile Card (thermostat & presets) + HVAC Fusion Status Card.",
  preview: true,
  getEntitySuggestion: (hass, entityId) => {
    var _a2, _b;
    const state = (_a2 = hass == null ? void 0 : hass.states) == null ? void 0 : _a2[entityId];
    if (!entityId.startsWith("climate.") || ((_b = state == null ? void 0 : state.attributes) == null ? void 0 : _b.current_boost) === void 0) {
      return null;
    }
    return {
      config: {
        type: "vertical-stack",
        cards: [
          {
            type: "tile",
            entity: entityId,
            features: [
              {
                type: "climate-preset-modes",
                style: "dropdown"
              }
            ]
          },
          {
            type: "custom:hvac-fusion-status-card",
            entity: entityId
          }
        ]
      }
    };
  }
});
window.customCards.push({
  type: "hvac-fusion-system-card",
  name: "HVAC Fusion System Card",
  description: "System-level overview with economic crossover, cost & baseline savings, producer states, and diagnostics.",
  preview: true,
  getEntitySuggestion: (hass, entityId) => {
    var _a2;
    const states = (hass == null ? void 0 : hass.states) || {};
    const attrs = (_a2 = states[entityId]) == null ? void 0 : _a2.attributes;
    if (!entityId.startsWith("sensor.") || !attrs) {
      return null;
    }
    const isSystemOrProducer = attrs.break_even_cop !== void 0 || attrs.producer_id !== void 0 && attrs.producer_type !== void 0 || attrs.fossil_fuel_baseline_cost_per_hr !== void 0 || attrs.savings_vs_fossil_fuel_total !== void 0;
    if (!isSystemOrProducer) {
      return null;
    }
    const primaryEntity = attrs.break_even_cop !== void 0 ? entityId : Object.keys(states).find(
      (id) => {
        var _a3, _b;
        return id.startsWith("sensor.") && ((_b = (_a3 = states[id]) == null ? void 0 : _a3.attributes) == null ? void 0 : _b.break_even_cop) !== void 0;
      }
    ) || entityId;
    return {
      config: {
        type: "custom:hvac-fusion-system-card",
        entity: primaryEntity
      }
    };
  }
});
export {
  DAYS_OF_WEEK,
  DAY_LABELS,
  DEFAULT_STATUS_DIAGNOSTICS,
  DEFAULT_SYSTEM_DIAGNOSTICS,
  DispatchEfficiencyStatus,
  ProducerState,
  ProducerType
};
//# sourceMappingURL=hvac-fusion-cards.js.map
