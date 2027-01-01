/**
 * 类 Overleaf 双向中英段落对齐引擎：
 * - 从中/英文科研段落提取跨语言强锚点（图表/公式编号、数值与单位、保留英文术语/缩写）
 * - 左 -> 右：根据译文段落锚点与相对顺序，在 PDF.js TextLayer 中定位最佳英文段落矩形
 * - 右 -> 左：根据 PDF 双击位置与英文上下文，在左侧助手回复中定位最佳中文译文段落并平滑高亮
 */

export type SyncAnchors = {
  figures: Set<string>
  citations: Set<string>
  sections: Set<string>
  rareTerms: Set<string>
  terms: Set<string>
  numbers: Set<string>
}

export type NormalizedRect = {
  left: number
  top: number
  width: number
  height: number
}

export type PdfLocateRequest = {
  seq: number
  fileId: string
  pageNum: number
  /** 当译文段本身没有明确页码角标时，允许跨全篇页结合锚点与全局进度搜索 */
  allowNeighborPages?: boolean
  anchors: SyncAnchors
  relativeIndex: number
  /** 该段落在左侧整篇对话译文中的全局进度（0..1），用于无页码角标全文翻译时的兜底定位 */
  globalRatio?: number
  sourceSnippet: string
}

const EN_STOP_WORDS = new Set([
  'the', 'and', 'for', 'with', 'from', 'that', 'this', 'which', 'using', 'based',
  'into', 'have', 'been', 'were', 'also', 'such', 'their', 'through', 'between',
  'other', 'more', 'most', 'some', 'these', 'those', 'than', 'then', 'when', 'where',
  'while', 'here', 'there', 'only', 'both', 'each', 'many', 'much', 'very', 'over',
  'under', 'after', 'before', 'about', 'above', 'below', 'within', 'without', 'along',
  'can', 'could', 'may', 'might', 'will', 'would', 'should', 'must', 'are', 'was',
  'not', 'but', 'has', 'had', 'its', 'our', 'all', 'any', 'one', 'two', 'three',
  'however', 'therefore', 'furthermore', 'moreover', 'although', 'because', 'since',
  'thus', 'hence', 'still', 'well', 'used', 'use', 'uses', 'show', 'shows', 'shown',
  'fig', 'figs', 'figure', 'figures', 'table', 'tables', 'ref', 'refs', 'section',
  'method', 'methods', 'approach', 'system', 'systems', 'result', 'results', 'paper',
  'study', 'work', 'proposed', 'different', 'various', 'high', 'low', 'new', 'first',
  'second', 'further', 'improve', 'improved', 'achieved', 'achieve', 'obtain', 'obtained',
  'reproduced', 'permission', 'copyright', 'society', 'ieee', 'wiley', 'optica', 'vch',
])

/** 标准化英文连字符断词与多余空白，便于中英文锚点对齐 */
const normalizeText = (raw: string): string =>
  raw
    .replace(/([A-Za-z])-\s*\n\s*([a-z])/g, '$1$2')
    .replace(/[–—−]/g, '-')
    .replace(/\s+/g, ' ')
    .trim()

/** 中英文高频学术章节双语映射，支持无页码译文直接标题互跳 */
const SECTION_SYNONYMS: Array<[RegExp, string]> = [
  [/(?:\babstract\b|摘要)/i, 'sec:abstract'],
  [/(?:\bintroduction\b|引言|绪论)/i, 'sec:intro'],
  [/(?:\bbackground\b|研究背景)/i, 'sec:bg'],
  [/(?:\bmethods?\b|\bmethodology\b|方法)/i, 'sec:methods'],
  [/(?:\bresults?\b|实验结果|结果)/i, 'sec:results'],
  [/(?:\bdiscussion\b|讨论)/i, 'sec:discussion'],
  [/(?:\bconclusions?\b|\boutlook\b|结论|总结与展望|展望)/i, 'sec:conclusion'],
  [/(?:\backnowledg(?:e)?ments?\b|致谢|鸣谢)/i, 'sec:ack'],
  [/(?:\breferences?\b|参考文献)/i, 'sec:refs'],
  [/(?:\bauthor\s+contributions?\b|作者贡献)/i, 'sec:contrib'],
  [/(?:\bcompeting\s+interests?\b|\bconflict\s+of\s+interest\b|利益冲突)/i, 'sec:conflict'],
  [/(?:\bdata\s+availability\b|数据可用性)/i, 'sec:data'],
  [/(?:\bcode\s+availability\b|代码可用性)/i, 'sec:code'],
  [/(?:\bsupplementary\b|\bappendix\b|补充材料|附录)/i, 'sec:supp'],
]

const pushCitationNumbers = (expr: string, out: Set<string>) => {
  for (const part of expr.split(/[,，、\s]+/)) {
    const p = part.trim()
    if (!p) continue
    const range = p.match(/^(\d{1,3})-(\d{1,3})$/)
    if (range) {
      const a = Number(range[1])
      const b = Number(range[2])
      if (a >= 1 && b >= a && b - a <= 12) {
        for (let n = a; n <= b; n++) out.add(`cite:${n}`)
      }
      continue
    }
    if (/^\d{1,3}$/.test(p)) {
      const n = Number(p)
      if (n >= 1 && n <= 600) out.add(`cite:${n}`)
    }
  }
}

/** 提取跨语言高区分度锚点：图表公式编号 + 文献引用号 + 双语章节名 + 数值 + 保留英文术语/缩写 */
export const extractSyncAnchors = (raw: string): SyncAnchors => {
  const text = normalizeText(raw)
  const figures = new Set<string>()
  const citations = new Set<string>()
  const sections = new Set<string>()
  const rareTerms = new Set<string>()
  const terms = new Set<string>()
  const numbers = new Set<string>()

  // 0. 学术章节双语归一（仅在较短标题或含明确章节词时生效）
  if (text.length <= 220) {
    for (const [re, tag] of SECTION_SYNONYMS) {
      if (re.test(text)) sections.add(tag)
    }
  }

  // 1. 图表/公式/参考文献编号（中英统一归一化）
  const figPatterns: Array<[RegExp, string]> = [
    [/(?:figs?\.?|figure|图)\s*(\d+)\s*(?:\(([a-z])\)|([a-z]))?/gi, 'fig'],
    [/(?:tables?|表)\s*(\d+)/gi, 'table'],
    [/(?:eqs?\.?|equation|公式|式)\s*\(?(\d+)\)?/gi, 'eq'],
    [/(?:refs?\.?|文献)\s*(\d+)/gi, 'ref'],
  ]
  for (const [re, prefix] of figPatterns) {
    let m: RegExpExecArray | null
    while ((m = re.exec(text)) !== null) {
      const num = m[1]
      const sub = (m[2] || m[3] || '').toLowerCase()
      figures.add(`${prefix}:${num}`)
      if (sub) {
        figures.add(`${prefix}:${num}${sub}`)
      }
    }
  }

  // 1.5 文献引用号（如中文译文 [8]、[8,10]、[2-5] 与英文词尾上标 responses15.、observations2-5）
  const bracketCiteRe = /\[(\d{1,3}(?:\s*[-,]\s*\d{1,3})*)\]/g
  let bm: RegExpExecArray | null
  while ((bm = bracketCiteRe.exec(text)) !== null) {
    pushCitationNumbers(bm[1], citations)
  }
  const supCiteRe = /[A-Za-z][.,;:]?(\d{1,3}(?:[-,]\d{1,3})*)(?=[.,;:\s)]|$)/g
  let sm: RegExpExecArray | null
  while ((sm = supCiteRe.exec(text)) !== null) {
    // 排除像 TiO2 / H2O / 3D / S1 这种短化学式/变量，仅保留跟在至少 3 个小写字母后的文献引用号
    const startIdx = sm.index
    const before = text.slice(Math.max(0, startIdx - 3), startIdx + 1)
    if (/[a-z]{3,}$/.test(before)) {
      pushCitationNumbers(sm[1], citations)
    }
  }

  // 2. 带小数点、百分号、物理单位或 >= 2 位的数值锚点
  const numRe = /\b\d+(?:\.\d+)?(?:\s*(?:nm|um|μm|mm|cm|m|ghz|thz|mhz|khz|hz|ev|db|%|°|deg|ms|ns|ps|fs|mw|kw|w|v|k))?\b/gi
  let nm: RegExpExecArray | null
  while ((nm = numRe.exec(text)) !== null) {
    const token = nm[0].toLowerCase().replace(/\s+/g, '')
    if (/^\d$/.test(token)) continue
    numbers.add(token)
    const bare = token.match(/^\d+(?:\.\d+)?/)?.[0]
    if (bare && !/^\d$/.test(bare)) {
      numbers.add(bare)
    }
  }

  // 3. 英文单词、术语与缩写（含 2 字母纯大写缩写如 AI / CS / ML / 2D / 3D）
  const wordRe = /\b(?:[A-Z]{2}|[0-9][A-Z]|[A-Za-z][A-Za-z0-9-]{2,})\b/g
  let wm: RegExpExecArray | null
  while ((wm = wordRe.exec(text)) !== null) {
    const orig = wm[0]
    const lower = orig.toLowerCase().replace(/^-+|-+$/g, '')
    if (lower.length < 2 || EN_STOP_WORDS.has(lower)) continue
    if (/^pp?\d+$/.test(lower)) continue
    terms.add(lower)
    const isAcronymOrProper =
      /^[A-Z]{2,}[0-9]*$/.test(orig) ||
      /^[0-9][A-Z]$/.test(orig) ||
      /[A-Z].*[A-Z]/.test(orig) ||
      /[A-Za-z]+\d+/.test(orig) ||
      (orig.length >= 6 && /^[A-Z][a-z]+/.test(orig))
    if (isAcronymOrProper) {
      rareTerms.add(lower)
    }
    if (lower.includes('-')) {
      for (const part of lower.split('-')) {
        if (part.length >= 4 && !EN_STOP_WORDS.has(part)) {
          terms.add(part)
        }
      }
    }
  }

  return { figures, citations, sections, rareTerms, terms, numbers }
}

/** 计算两组跨语言锚点的匹配得分 */
export const scoreAnchorMatch = (a: SyncAnchors, b: SyncAnchors): number => {
  let score = 0
  for (const sec of a.sections) {
    if (b.sections.has(sec)) {
      score += 18
    }
  }
  for (const fig of a.figures) {
    if (b.figures.has(fig)) {
      score += /[a-z]$/.test(fig) ? 16 : 7
    }
  }
  let citeHits = 0
  for (const c of a.citations) {
    if (b.citations.has(c)) {
      citeHits += 1
      // 最多计 4 个引用号，防止超长参考文献列表凭数字堆高分
      if (citeHits <= 4) score += 9
    }
  }
  for (const rt of a.rareTerms) {
    if (b.rareTerms.has(rt) || b.terms.has(rt)) {
      score += 10
    }
  }
  for (const t of a.terms) {
    if (a.rareTerms.has(t)) continue
    if (b.terms.has(t)) {
      score += t.length >= 7 ? 6 : 4
    }
  }
  for (const n of a.numbers) {
    if (b.numbers.has(n)) {
      score += /[a-z%μ°]/.test(n) || n.includes('.') ? 7 : 3.5
    }
  }
  return score
}

export const hasStrongAnchors = (a: SyncAnchors): boolean =>
  a.sections.size > 0 ||
  a.figures.size > 0 ||
  a.citations.size > 0 ||
  a.rareTerms.size > 0 ||
  a.terms.size > 0 ||
  a.numbers.size > 0

type SpanBox = {
  text: string
  left: number
  top: number
  right: number
  bottom: number
  height: number
}

type LineBox = SpanBox

type ClusterBlock = {
  lines: LineBox[]
  text: string
  left: number
  top: number
  right: number
  bottom: number
  column: number // 0 = 左栏/通栏, 1 = 右栏
}

/**
 * 将 PDF.js TextLayer 内的零散 span 按双栏/单栏阅读习惯聚合成视觉段落块。
 */
const clusterTextLayerBlocks = (textLayerEl: HTMLElement): ClusterBlock[] => {
  const layerRect = textLayerEl.getBoundingClientRect()
  if (layerRect.width <= 10 || layerRect.height <= 10) return []

  const spans: SpanBox[] = []
  const children = textLayerEl.querySelectorAll<HTMLElement>('span')
  for (const sp of children) {
    const txt = (sp.textContent || '').trim()
    if (!txt) continue
    const r = sp.getBoundingClientRect()
    if (r.width <= 0.5 || r.height <= 0.5) continue
    const left = Math.max(0, (r.left - layerRect.left) / layerRect.width)
    const top = Math.max(0, (r.top - layerRect.top) / layerRect.height)
    const right = Math.min(1, (r.right - layerRect.left) / layerRect.width)
    const bottom = Math.min(1, (r.bottom - layerRect.top) / layerRect.height)
    spans.push({
      text: txt,
      left,
      top,
      right,
      bottom,
      height: Math.max(0.006, bottom - top),
    })
  }
  if (spans.length === 0) return []

  // 判断是否为明显双栏：统计严格落在左半和右半的 span 数量
  let leftOnly = 0
  let rightOnly = 0
  let centerCross = 0
  for (const sp of spans) {
    if (sp.right < 0.515) leftOnly += 1
    else if (sp.left > 0.485) rightOnly += 1
    else centerCross += 1
  }
  const isTwoColumn = leftOnly >= 10 && rightOnly >= 10 && centerCross < (leftOnly + rightOnly) * 0.45

  const getColumn = (sp: SpanBox): number => {
    if (!isTwoColumn) return 0
    if (sp.left > 0.485) return 1
    if (sp.right < 0.52) return 0
    // 跨栏块（如大标题/通栏图注）按单栏处理，归 0
    return 0
  }

  // 按 (列, y, x) 排序并合并同一视觉行
  const sorted = [...spans].sort((a, b) => {
    const colDiff = getColumn(a) - getColumn(b)
    if (colDiff !== 0) return colDiff
    if (Math.abs(a.top - b.top) > Math.min(a.height, b.height) * 0.55) {
      return a.top - b.top
    }
    return a.left - b.left
  })

  const lines: Array<LineBox & { column: number }> = []
  for (const sp of sorted) {
    const col = getColumn(sp)
    const prev = lines[lines.length - 1]
    const sameLine =
      prev &&
      prev.column === col &&
      Math.abs(sp.top - prev.top) <= Math.max(prev.height, sp.height) * 0.65 &&
      sp.left - prev.right < 0.14
    if (sameLine) {
      const gap = sp.left - prev.right > 0.003 ? ' ' : ''
      prev.text = `${prev.text}${gap}${sp.text}`
      prev.left = Math.min(prev.left, sp.left)
      prev.top = Math.min(prev.top, sp.top)
      prev.right = Math.max(prev.right, sp.right)
      prev.bottom = Math.max(prev.bottom, sp.bottom)
      prev.height = Math.max(prev.height, sp.height)
    } else {
      lines.push({ ...sp, column: col })
    }
  }

  // 将同栏中行距相近的视觉行聚合成段落块
  const blocks: ClusterBlock[] = []
  for (const line of lines) {
    const prev = blocks[blocks.length - 1]
    const lastLine = prev?.lines[prev.lines.length - 1]
    const vGap = lastLine ? line.top - lastLine.bottom : 999
    const lineH = lastLine ? Math.max(lastLine.height, line.height) : line.height
    const horizOverlap =
      prev && Math.min(prev.right, line.right) - Math.max(prev.left, line.left) > -0.06
    const shouldMerge =
      prev &&
      prev.column === line.column &&
      horizOverlap &&
      vGap >= -lineH * 0.4 &&
      vGap <= lineH * 1.45 &&
      prev.lines.length < 18

    if (shouldMerge) {
      prev.lines.push(line)
      prev.text = `${prev.text}\n${line.text}`
      prev.left = Math.min(prev.left, line.left)
      prev.top = Math.min(prev.top, line.top)
      prev.right = Math.max(prev.right, line.right)
      prev.bottom = Math.max(prev.bottom, line.bottom)
    } else {
      blocks.push({
        lines: [line],
        text: line.text,
        left: line.left,
        top: line.top,
        right: line.right,
        bottom: line.bottom,
        column: line.column,
      })
    }
  }

  return blocks
}

/**
 * 方向一（左 -> 右）：在指定 PDF 页的 TextLayer 中找出最匹配译文段落的英文区域归一化矩形。
 */
export const locatePdfRegionInTextLayer = (
  textLayerEl: HTMLElement,
  anchors: SyncAnchors,
  relativeIndex: number
): { rect: NormalizedRect; score: number; matchedBy: 'anchor' | 'position' } | null => {
  const blocks = clusterTextLayerBlocks(textLayerEl)
  if (blocks.length === 0) return null

  // 过滤掉极短页眉页码块（仅当存在其它正文块时）
  const meaningful = blocks.filter((b) => b.text.length >= 24)
  const candidates = meaningful.length > 0 ? meaningful : blocks

  let bestBlock = candidates[0]
  let bestScore = -1
  let bestAnchorScore = 0

  for (let i = 0; i < candidates.length; i++) {
    const b = candidates[i]
    const bAnchors = extractSyncAnchors(b.text)
    const anchorScore = scoreAnchorMatch(anchors, bAnchors)
    const blockRatio = candidates.length > 1 ? i / (candidates.length - 1) : 0.5
    const posBonus = (1 - Math.abs(blockRatio - relativeIndex)) * 2.5
    const total = anchorScore + posBonus
    if (total > bestScore) {
      bestScore = total
      bestAnchorScore = anchorScore
      bestBlock = b
    }
  }

  // 如果命中的视觉块比较长（> 6 行）且有强锚点，用 4 行滑窗进一步收紧高亮框到最相关的句子区
  let targetRect = {
    left: bestBlock.left,
    top: bestBlock.top,
    right: bestBlock.right,
    bottom: bestBlock.bottom,
  }
  if (bestAnchorScore > 0 && bestBlock.lines.length > 6) {
    const winSize = 5
    let bestSubScore = -1
    for (let start = 0; start <= bestBlock.lines.length - winSize; start++) {
      const subLines = bestBlock.lines.slice(start, start + winSize)
      const subText = subLines.map((l) => l.text).join('\n')
      const subScore = scoreAnchorMatch(anchors, extractSyncAnchors(subText))
      if (subScore > bestSubScore) {
        bestSubScore = subScore
        targetRect = {
          left: Math.min(...subLines.map((l) => l.left)),
          top: Math.min(...subLines.map((l) => l.top)),
          right: Math.max(...subLines.map((l) => l.right)),
          bottom: Math.max(...subLines.map((l) => l.bottom)),
        }
      }
    }
  }

  const padX = 0.008
  const padY = 0.005
  const left = Math.max(0, targetRect.left - padX)
  const top = Math.max(0, targetRect.top - padY)
  const right = Math.min(1, targetRect.right + padX)
  const bottom = Math.min(1, targetRect.bottom + padY)

  return {
    rect: {
      left,
      top,
      width: Math.max(0.04, right - left),
      height: Math.max(0.018, bottom - top),
    },
    score: bestAnchorScore,
    matchedBy: bestAnchorScore > 0 ? 'anchor' : 'position',
  }
}

/**
 * 在整篇已解析 pages 文本中，综合跨语言锚点与全局阅读进度推测最可能命中的页码
 * （解决长篇全文翻译没有 [p.X] 页码角标时无法跨页跳准的问题）。
 */
export const guessBestPageFromParsedPages = (
  pages: Array<{ pageNum: number; text: string }>,
  anchors: SyncAnchors,
  preferredPage: number,
  globalRatio?: number
): number => {
  if (pages.length === 0) return preferredPage
  const total = pages.length
  const expectedPage =
    typeof globalRatio === 'number' && total > 1
      ? 1 + Math.max(0, Math.min(1, globalRatio)) * (total - 1)
      : preferredPage

  const hasAnchors = hasStrongAnchors(anchors)
  if (!hasAnchors) {
    return Math.max(1, Math.min(total, Math.round(expectedPage)))
  }

  let bestPage = Math.max(1, Math.min(total, Math.round(expectedPage)))
  let bestScore = -1
  for (const p of pages) {
    const anchorScore = scoreAnchorMatch(anchors, extractSyncAnchors(p.text))
    const pageDistRatio = total > 1 ? Math.abs(p.pageNum - expectedPage) / (total - 1) : 0
    // 越靠近全局期望页，加分越高（最高 6 分），有效打破同名术语跨页重名的歧义
    const progressBonus = Math.max(0, 1 - pageDistRatio * 2.2) * 6
    const curBonus = p.pageNum === preferredPage ? 1.2 : 0
    const totalScore = anchorScore + progressBonus + curBonus
    if (totalScore > bestScore && (anchorScore >= 4 || typeof globalRatio === 'number')) {
      bestScore = totalScore
      bestPage = p.pageNum
    }
  }
  return bestPage
}

/** 从一段左栏 DOM 节点中提取显式页码引用 */
const readDirectDocCitations = (el: HTMLElement): Array<{ fileId: string; page: number }> => {
  const cites: Array<{ fileId: string; page: number }> = []
  const buttons = el.querySelectorAll<HTMLElement>('[data-doc-file-id][data-doc-page]')
  for (const btn of buttons) {
    const fileId = btn.dataset.docFileId || ''
    const page = Number(btn.dataset.docPage || '0')
    if (fileId && page >= 1) {
      cites.push({ fileId, page })
    }
  }
  return cites
}

/** 从文本里识别中文/英文显式页码提示（如 "第 5 页" / "p.5"） */
const readTextPageHints = (text: string): number[] => {
  const pages: number[] = []
  const re = /(?:第\s*(\d+)\s*页|\bpp?\.(\d+))/gi
  let m: RegExpExecArray | null
  while ((m = re.exec(text)) !== null) {
    const n = Number(m[1] || m[2])
    if (n >= 1 && n <= 2000 && !pages.includes(n)) pages.push(n)
  }
  return pages
}

/** 获取一条助手消息容器下不重叠的块级可读段落节点 */
const collectReadableBlocks = (markdownRoot: HTMLElement): HTMLElement[] => {
  const raw = Array.from(
    markdownRoot.querySelectorAll<HTMLElement>('p, li, blockquote, h1, h2, h3, h4')
  )
  return raw.filter((el) => {
    const tag = el.tagName
    // 若 li / blockquote 内部已有子段落 p，避免重复匹配外层容器
    if ((tag === 'LI' || tag === 'BLOCKQUOTE') && el.querySelector('p')) {
      return false
    }
    const text = (el.textContent || '').trim()
    return text.length >= 6
  })
}

/**
 * 左侧双击某个段落时，提取其归属的文件 ID、目标页码、跨语言锚点与同页相对序号。
 */
export const extractLeftParagraphSyncTarget = (
  clickedEl: HTMLElement,
  markdownRoot: HTMLElement,
  activePdfId: string,
  activePdfPage: number
): {
  fileId: string
  pageNum: number
  hasExplicitPage: boolean
  anchors: SyncAnchors
  relativeIndex: number
  globalRatio: number
  snippet: string
} | null => {
  const block = clickedEl.closest<HTMLElement>('p, li, blockquote, h1, h2, h3, h4')
  if (!block || !markdownRoot.contains(block)) return null

  const text = (block.textContent || '').trim()
  if (text.length < 4) return null

  const blocks = collectReadableBlocks(markdownRoot)
  const blockIdx = blocks.indexOf(block)

  // 1. 优先看该段自身携带的 docCitation
  const direct = readDirectDocCitations(block)
  const directForActive = direct.find((c) => c.fileId === activePdfId) ?? direct[0]

  let fileId = directForActive?.fileId || activePdfId
  let pageNum = directForActive?.page || 0
  let hasExplicitPage = Boolean(directForActive)

  if (!pageNum) {
    const textPages = readTextPageHints(text)
    if (textPages.length > 0) {
      pageNum = textPages[0]
      hasExplicitPage = true
    }
  }

  // 2. 若本段没标页码，向同消息前后最近的段落继承页码（先向后找末尾标注，再向前找起始标注）
  if (!pageNum && blockIdx >= 0) {
    for (let offset = 1; offset <= 6; offset++) {
      const after = blocks[blockIdx + offset]
      if (after) {
        const c = readDirectDocCitations(after).find((x) => x.fileId === activePdfId)
        if (c) {
          fileId = c.fileId
          pageNum = c.page
          hasExplicitPage = true
          break
        }
      }
      const before = blocks[blockIdx - offset]
      if (before) {
        const c = readDirectDocCitations(before).find((x) => x.fileId === activePdfId)
        if (c) {
          fileId = c.fileId
          pageNum = c.page
          hasExplicitPage = true
          break
        }
      }
    }
  }

  // 3. 估算该段在同页段落组中的相对位置（0..1）
  let relativeIndex = 0.5
  if (blockIdx >= 0 && blocks.length > 1) {
    const samePageIndices: number[] = []
    if (pageNum > 0) {
      let currentInherited = 0
      for (let i = 0; i < blocks.length; i++) {
        const c = readDirectDocCitations(blocks[i]).find((x) => x.fileId === fileId)
        if (c) currentInherited = c.page
        const hints = c ? [c.page] : readTextPageHints(blocks[i].textContent || '')
        const p = hints[0] || currentInherited
        if (p === pageNum || i === blockIdx) {
          if (p === pageNum) samePageIndices.push(i)
        }
      }
    }
    const posInGroup = samePageIndices.indexOf(blockIdx)
    if (posInGroup >= 0 && samePageIndices.length > 1) {
      relativeIndex = posInGroup / (samePageIndices.length - 1)
    } else {
      relativeIndex = blockIdx / (blocks.length - 1)
    }
  }

  // 计算该段落在整个对话全部助手回复段落中的全局进度（0..1）
  let globalRatio = relativeIndex
  const scrollEl = document.querySelector<HTMLElement>('.stepchat-msg-scroll')
  if (scrollEl) {
    const allRoots = Array.from(
      scrollEl.querySelectorAll<HTMLElement>('.ds-assistant-message-main-content')
    )
    const allBlocks: HTMLElement[] = []
    for (const r of allRoots) {
      allBlocks.push(...collectReadableBlocks(r))
    }
    const gIdx = allBlocks.indexOf(block)
    if (gIdx >= 0 && allBlocks.length > 1) {
      globalRatio = gIdx / (allBlocks.length - 1)
    }
  }

  return {
    fileId,
    pageNum: pageNum || activePdfPage,
    hasExplicitPage,
    anchors: extractSyncAnchors(text),
    relativeIndex,
    globalRatio,
    snippet: text.slice(0, 120),
  }
}

let activeLeftHighlightTimer: number | null = null
let activeLeftHighlightedEl: HTMLElement | null = null

const flashLeftParagraph = (el: HTMLElement) => {
  if (activeLeftHighlightedEl && activeLeftHighlightedEl !== el) {
    activeLeftHighlightedEl.classList.remove('stepchat-sync-highlight')
  }
  if (activeLeftHighlightTimer !== null) {
    window.clearTimeout(activeLeftHighlightTimer)
  }
  el.classList.remove('stepchat-sync-highlight')
  // 触发一次 reflow 以便连续双击同一段时重新播放高亮动画
  void el.offsetWidth
  el.classList.add('stepchat-sync-highlight')
  activeLeftHighlightedEl = el
  activeLeftHighlightTimer = window.setTimeout(() => {
    el.classList.remove('stepchat-sync-highlight')
    if (activeLeftHighlightedEl === el) activeLeftHighlightedEl = null
    activeLeftHighlightTimer = null
  }, 2500)
}

/**
 * 方向二（右 -> 左）：在右侧 PDF/Markdown 双击某段英文后，在左侧对话中找到对应中文译文段并平滑滚入高亮。
 * 兼容有 [p.X] 角标的分页回复，也兼容无页码角标的长篇「翻译全文」对话（借助引用号/双语章节/全局进度协同对齐）。
 */
export const jumpFromPdfToTranslation = ({
  fileId,
  pageNum,
  totalPages = 1,
  clickedText,
  contextText,
  yRatio,
}: {
  fileId: string
  pageNum: number
  totalPages?: number
  clickedText: string
  contextText: string
  yRatio: number
}): { matched: boolean; anchorMatched: boolean } => {
  const scrollEl = document.querySelector<HTMLElement>('.stepchat-msg-scroll')
  if (!scrollEl) return { matched: false, anchorMatched: false }

  const roots = Array.from(
    scrollEl.querySelectorAll<HTMLElement>('.ds-assistant-message-main-content')
  )
  if (roots.length === 0) return { matched: false, anchorMatched: false }

  const pdfAnchors = extractSyncAnchors(`${clickedText} ${contextText}`)
  const pdfGlobalRatio =
    totalPages > 1
      ? Math.max(0, Math.min(1, (pageNum - 1 + Math.max(0, Math.min(1, yRatio))) / totalPages))
      : Math.max(0, Math.min(1, yRatio))

  type Candidate = {
    el: HTMLElement
    pageMatch: 'direct' | 'inherited' | 'neighbor' | 'other' | 'unknown'
    anchorScore: number
    groupIndex: number
    groupTotal: number
    globalIndex: number
    orderWeight: number
  }
  const candidates: Candidate[] = []
  let globalCounter = 0

  roots.forEach((root, msgIdx) => {
    const blocks = collectReadableBlocks(root)
    if (blocks.length === 0) return

    const explicitPages: Array<Set<number>> = blocks.map((b) => {
      const set = new Set<number>()
      for (const c of readDirectDocCitations(b)) {
        if (c.fileId === fileId) set.add(c.page)
      }
      if (set.size === 0) {
        for (const p of readTextPageHints(b.textContent || '')) {
          set.add(p)
        }
      }
      return set
    })

    const inferredPage: number[] = new Array(blocks.length).fill(0)
    let lastSeen = 0
    for (let i = 0; i < blocks.length; i++) {
      if (explicitPages[i].size > 0) {
        lastSeen = [...explicitPages[i]][0]
        inferredPage[i] = lastSeen
      } else if (lastSeen > 0) {
        inferredPage[i] = lastSeen
      }
    }
    let nextSeen = 0
    for (let i = blocks.length - 1; i >= 0; i--) {
      if (explicitPages[i].size > 0) {
        nextSeen = [...explicitPages[i]][0]
      } else if (inferredPage[i] === 0 && nextSeen > 0) {
        inferredPage[i] = nextSeen
      }
    }

    const pageGroupIndices: number[] = []
    for (let i = 0; i < blocks.length; i++) {
      if (explicitPages[i].has(pageNum) || inferredPage[i] === pageNum) {
        pageGroupIndices.push(i)
      }
    }

    for (let i = 0; i < blocks.length; i++) {
      const el = blocks[i]
      const text = (el.textContent || '').trim()
      const zhAnchors = extractSyncAnchors(text)
      const anchorScore = scoreAnchorMatch(pdfAnchors, zhAnchors)

      let pageMatch: Candidate['pageMatch'] = 'unknown'
      if (explicitPages[i].has(pageNum)) {
        pageMatch = 'direct'
      } else if (inferredPage[i] === pageNum) {
        pageMatch = 'inherited'
      } else if (
        [...explicitPages[i]].some((p) => Math.abs(p - pageNum) === 1) ||
        (inferredPage[i] > 0 && Math.abs(inferredPage[i] - pageNum) === 1)
      ) {
        pageMatch = 'neighbor'
      } else if (explicitPages[i].size > 0 || inferredPage[i] > 0) {
        pageMatch = 'other'
      }

      const posInGroup = pageGroupIndices.indexOf(i)
      candidates.push({
        el,
        pageMatch,
        anchorScore,
        groupIndex: posInGroup >= 0 ? posInGroup : i,
        groupTotal: posInGroup >= 0 ? pageGroupIndices.length : blocks.length,
        globalIndex: globalCounter++,
        orderWeight: msgIdx * 0.05,
      })
    }
  })

  if (candidates.length === 0) return { matched: false, anchorMatched: false }

  const totalCandidates = candidates.length
  const hasAnyExplicitPage = candidates.some((c) => c.pageMatch !== 'unknown')

  let best: Candidate | null = null
  let bestScore = -999

  for (const c of candidates) {
    let pageScore = 0
    if (c.pageMatch === 'direct') pageScore = 18
    else if (c.pageMatch === 'inherited') pageScore = 13
    else if (c.pageMatch === 'neighbor') pageScore = 4
    else if (c.pageMatch === 'other') pageScore = -10

    const ratio = c.groupTotal > 1 ? c.groupIndex / (c.groupTotal - 1) : 0.5
    const leftGlobalRatio = totalCandidates > 1 ? c.globalIndex / (totalCandidates - 1) : 0.5

    let posBonus = 0
    if (c.pageMatch === 'direct' || c.pageMatch === 'inherited') {
      posBonus = (1 - Math.abs(ratio - yRatio)) * 5.5
    } else if (!hasAnyExplicitPage && totalCandidates >= 4) {
      // 全篇无页码角标的连续长译文：用全局进度贴近度平滑锚定区间
      const dist = Math.abs(leftGlobalRatio - pdfGlobalRatio)
      posBonus = Math.max(0, 1 - dist * 2.4) * 7.5
    }

    const total = pageScore + c.anchorScore * 1.45 + posBonus + c.orderWeight
    if (total > bestScore) {
      bestScore = total
      best = c
    }
  }

  // 若对话里有显式页码且命中点既非同页又缺乏强锚点，才拒绝误跳；无页码全文翻译则放行全局匹配
  if (!best || (best.pageMatch === 'other' && best.anchorScore < 8) || bestScore < 3.5) {
    return { matched: false, anchorMatched: false }
  }

  const containerRect = scrollEl.getBoundingClientRect()
  const targetRect = best.el.getBoundingClientRect()
  const idealTop =
    targetRect.top -
    containerRect.top +
    scrollEl.scrollTop -
    Math.max(48, Math.round(scrollEl.clientHeight * 0.28))

  scrollEl.scrollTo({ top: Math.max(0, idealTop), behavior: 'smooth' })
  flashLeftParagraph(best.el)
  return { matched: true, anchorMatched: best.anchorScore > 0 }
}

/**
 * 从 TextLayer 中提取鼠标双击或划选处周边约 1~2 句完整英文上下文，供语境查词与双向定位。
 */
export const extractSurroundingEnglishContext = (
  textLayerEl: HTMLElement,
  anchorNode: Node | null,
  fallbackText: string
): string => {
  const anchorSpan =
    anchorNode instanceof HTMLElement
      ? anchorNode.closest('span')
      : anchorNode?.parentElement?.closest('span')
  if (!anchorSpan || !textLayerEl.contains(anchorSpan)) {
    return normalizeText(fallbackText).slice(0, 420)
  }
  const spans = Array.from(textLayerEl.querySelectorAll<HTMLElement>('span'))
  const idx = spans.indexOf(anchorSpan)
  if (idx < 0) return normalizeText(fallbackText).slice(0, 420)

  const anchorRect = anchorSpan.getBoundingClientRect()
  const layerRect = textLayerEl.getBoundingClientRect()
  const anchorCenterX = (anchorRect.left + anchorRect.right) / 2 - layerRect.left
  const isRightHalf = anchorCenterX > layerRect.width * 0.5

  // 只采集同栏内邻近上下最多 14 个 span，防止把对面栏句子混入
  const start = Math.max(0, idx - 12)
  const end = Math.min(spans.length, idx + 15)
  const pieces: string[] = []
  for (let i = start; i < end; i++) {
    const sp = spans[i]
    const r = sp.getBoundingClientRect()
    const cx = (r.left + r.right) / 2 - layerRect.left
    const sameSide =
      Math.abs(r.top - anchorRect.top) < 160 &&
      (r.width > layerRect.width * 0.55 || (cx > layerRect.width * 0.48) === isRightHalf)
    if (sameSide) {
      const t = (sp.textContent || '').trim()
      if (t) pieces.push(t)
    }
  }
  const combined = normalizeText(pieces.join(' '))
  return combined.slice(0, 520) || normalizeText(fallbackText).slice(0, 420)
}
