import type { ReactNode } from 'react'

// A port of the backend's safe maths grammar (backend/app/services/visual_math.py):
// numbers, single-letter variables, pi, e, + - * / ^, parentheses, implicit
// multiplication (2x, 3(x+1)), sqrt sin cos tan log (base 10) ln exp abs.
// No eval / new Function (the CSP forbids it, and recipes come from a model).
// The backend already checked the maths; this only evaluates for plotting and
// formats for display.

const FUNCTIONS: Record<string, (v: number) => number> = {
  sqrt: Math.sqrt, sin: Math.sin, cos: Math.cos, tan: Math.tan,
  log: Math.log10, ln: Math.log, exp: Math.exp, abs: Math.abs,
}
const CONSTANTS: Record<string, number> = { pi: Math.PI, e: Math.E }
const NAMES = [...Object.keys(FUNCTIONS), ...Object.keys(CONSTANTS)].sort((a, b) => b.length - a.length)

type Tok = { t: 'num' | 'var' | 'func' | 'const' | 'op'; v: string }

function normalise(text: string): string {
  return text.replace(/×|·/g, '*').replace(/−/g, '-').replace(/÷/g, '/').replace(/²/g, '^2')
}

export function tokenize(raw: string): Tok[] {
  const text = normalise(raw)
  const re = /\s*(?:(\d+\.?\d*|\.\d+)|([a-zA-Z]+)|(<=|>=|[-+*/^()=<>]))/y
  const out: Tok[] = []
  let pos = 0
  while (pos < text.length) {
    if (text.slice(pos).trim() === '') break
    re.lastIndex = pos
    const m = re.exec(text)
    if (!m) throw new Error(`unexpected ${text[pos]}`)
    const [, num, word, op] = m
    if (num) out.push({ t: 'num', v: num })
    else if (word) {
      let i = 0
      while (i < word.length) {
        const name = NAMES.find((n) => word.startsWith(n, i))
        if (name) { out.push({ t: name in FUNCTIONS ? 'func' : 'const', v: name }); i += name.length }
        else { out.push({ t: 'var', v: word[i] }); i += 1 }
      }
    } else out.push({ t: 'op', v: op })
    pos = re.lastIndex
  }
  return out
}

type Node =
  | { k: 'num'; v: number } | { k: 'var'; n: string } | { k: 'neg'; a: Node }
  | { k: 'bin'; op: string; a: Node; b: Node } | { k: 'call'; f: string; a: Node }

class Parser {
  i = 0
  constructor(public toks: Tok[]) {}
  peek(): Tok | undefined { return this.toks[this.i] }
  take(): Tok | undefined { return this.toks[this.i++] }
  expr(): Node {
    let n = this.term()
    while (this.peek()?.t === 'op' && (this.peek()!.v === '+' || this.peek()!.v === '-')) {
      const op = this.take()!.v
      n = { k: 'bin', op, a: n, b: this.term() }
    }
    return n
  }
  term(): Node {
    let n = this.unary()
    for (;;) {
      const p = this.peek()
      if (p?.t === 'op' && (p.v === '*' || p.v === '/')) { this.take(); n = { k: 'bin', op: p.v, a: n, b: this.unary() } }
      else if (p && (p.t === 'num' || p.t === 'var' || p.t === 'func' || p.t === 'const' || (p.t === 'op' && p.v === '('))) {
        n = { k: 'bin', op: '*', a: n, b: this.power() } // implicit multiplication
      } else return n
    }
  }
  unary(): Node {
    const p = this.peek()
    if (p?.t === 'op' && p.v === '-') { this.take(); return { k: 'neg', a: this.unary() } }
    if (p?.t === 'op' && p.v === '+') { this.take(); return this.unary() }
    return this.power()
  }
  power(): Node {
    const base = this.atom()
    const p = this.peek()
    if (p?.t === 'op' && p.v === '^') { this.take(); return { k: 'bin', op: '^', a: base, b: this.unary() } }
    return base
  }
  atom(): Node {
    const tok = this.take()
    if (!tok) throw new Error('unexpected end')
    if (tok.t === 'num') return { k: 'num', v: parseFloat(tok.v) }
    if (tok.t === 'const') return { k: 'num', v: CONSTANTS[tok.v] }
    if (tok.t === 'var') return { k: 'var', n: tok.v }
    if (tok.t === 'func') return { k: 'call', f: tok.v, a: this.power() }
    if (tok.t === 'op' && tok.v === '(') {
      const n = this.expr()
      if (this.take()?.v !== ')') throw new Error('missing )')
      return n
    }
    throw new Error(`unexpected ${tok.v}`)
  }
}

export function parseExpression(text: string): Node {
  const p = new Parser(tokenize(text))
  const n = p.expr()
  if (p.i < p.toks.length) throw new Error('trailing input')
  return n
}

export function evaluate(n: Node, env: Record<string, number>): number {
  switch (n.k) {
    case 'num': return n.v
    case 'var': return env[n.n] ?? NaN
    case 'neg': return -evaluate(n.a, env)
    case 'call': return FUNCTIONS[n.f](evaluate(n.a, env))
    case 'bin': {
      const a = evaluate(n.a, env), b = evaluate(n.b, env)
      if (n.op === '+') return a + b
      if (n.op === '-') return a - b
      if (n.op === '*') return a * b
      if (n.op === '/') return a / b
      return Math.pow(a, b)
    }
  }
}

/** y = f(x) as a function; null when the expression doesn't parse. */
export function compileFunctionOfX(expression: string): ((x: number) => number) | null {
  try {
    const node = parseExpression(expression)
    return (x: number) => evaluate(node, { x })
  } catch {
    return null
  }
}

// ── Display: ASCII maths → readable text (superscripts, √, ×, ≤) ───────────

/** Renders ASCII maths as text nodes: `x^2` → x², `sqrt(x+1)` → √(x+1), `*` → ×. */
export function MathText({ expr, className }: { expr: string; className?: string }) {
  return <span className={className}>{formatMath(expr)}</span>
}

export function formatMath(expr: string): ReactNode[] {
  const s = normalise(expr).replace(/<=/g, '≤').replace(/>=/g, '≥')
  const out: ReactNode[] = []
  let i = 0, key = 0, buf = ''
  const flush = () => { if (buf) { out.push(buf); buf = '' } }
  while (i < s.length) {
    const c = s[i]
    if (c === '^') {
      // exponent: a parenthesised group, or a run of digits/letters
      let j = i + 1, sup = ''
      if (s[j] === '(') {
        let depth = 0
        for (; j < s.length; j++) {
          if (s[j] === '(') depth++
          else if (s[j] === ')') { depth--; if (depth === 0) { j++; break } }
        }
        sup = s.slice(i + 2, j - 1)
      } else {
        if (s[j] === '-') j++
        while (j < s.length && /[0-9a-zA-Z.]/.test(s[j])) j++
        sup = s.slice(i + 1, j)
      }
      flush()
      out.push(<sup key={key++}>{formatMath(sup)}</sup>)
      i = j
      continue
    }
    if (s.startsWith('sqrt', i)) { buf += '√'; i += 4; continue }
    if (s.startsWith('pi', i) && !/[a-zA-Z]/.test(s[i + 2] ?? '')) { buf += 'π'; i += 2; continue }
    if (c === '*' || c === '/') {
      buf = buf.trimEnd() + (c === '*' ? ' × ' : ' ÷ ')
      i++
      while (s[i] === ' ') i++
      continue
    }
    buf += c
    i++
  }
  flush()
  return out
}

/** Short, human number: 12742000 → "12,742,000"; 0.00001 → "1e-5". */
export function fmtNumber(v: number): string {
  if (v !== 0 && (Math.abs(v) < 0.001 || Math.abs(v) >= 1e12)) return v.toExponential(1).replace('.0e', 'e').replace('e+', 'e')
  if (Math.abs(v) >= 1000) return Math.round(v).toLocaleString('en')
  return Number(v.toPrecision(4)).toLocaleString('en', { maximumFractionDigits: 3 })
}
