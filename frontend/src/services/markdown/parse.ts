import type { Node as MdAstNode, Nodes, Parent, RootContent, Root, Text } from 'mdast'
import { findAndReplace } from 'mdast-util-find-and-replace'
import { fromMarkdown } from 'mdast-util-from-markdown'
import { gfmFromMarkdown } from 'mdast-util-gfm'
import { mathFromMarkdown } from 'mdast-util-math'
import { gfm } from 'micromark-extension-gfm'
import { math } from 'micromark-extension-llm-math'
import type { FileAttachment } from '../chat/types.js'
import type { Source } from '../chat/view.js'

/** 正文里的 [citation:N]，已换成对应来源 */
export interface CitationNode extends MdAstNode {
  type: 'citation'
  source: Source
}

/** 正文里的 [附件名 p.X]，替换为紧贴文字右上角的紧凑上标页码引用 */
export interface DocCitationNode extends MdAstNode {
  type: 'docCitation'
  file: FileAttachment
  page: number
  label: string
}

declare module 'mdast' {
  interface RootContentMap {
    citation: CitationNode
    docCitation: DocCitationNode
  }

  interface PhrasingContentMap {
    citation: CitationNode
    docCitation: DocCitationNode
  }
}

const text = (value: string): Text => ({ type: 'text', value })

const matchDocAttachment = (rawName: string, files: FileAttachment[]): FileAttachment | undefined => {
  const target = rawName.trim().toLowerCase()
  if (!target) return undefined
  const targetNoExt = target.replace(/\.pdf$/i, '')
  return (
    files.find((f) => f.name.toLowerCase() === target) ??
    files.find((f) => f.name.toLowerCase().replace(/\.pdf$/i, '') === targetNoExt) ??
    files.find((f) => f.name.toLowerCase().includes(target) || target.includes(f.name.toLowerCase()))
  )
}

/**
 * 解析正文，并把渲染器不单独处理的节点提前换掉，渲染时无需再读原文：
 * - 传入 sources 时，[citation:N] 换成角标节点，找不到来源的直接去掉
 * - 传入 docFiles 时，[附件名 p.X] 换成右上角可点击上标页码角标
 * - disableLink 时链接只保留文字
 * - 删除线保留原样的 ~ 定界符，脚注、引用式链接与定义显示原文
 */
export function toMdAst(
  input: string,
  {
    sources,
    docFiles,
    disableLink,
  }: { sources: Source[] | undefined; docFiles?: FileAttachment[]; disableLink: boolean }
): Root {
  const ast = fromMarkdown(input, {
    extensions: [
      // codeIndented 语法导致有前导空格的列表无法正常渲染
      { ...gfm(), disable: { null: ['codeIndented'] } },
      math({ singleDollarTextMath: true }),
    ],
    mdastExtensions: [gfmFromMarkdown(), mathFromMarkdown()],
  })
  if (sources) {
    const sourcesByIndex = new Map(sources.map((source) => [source.index, source]))
    findAndReplace(
      ast,
      [
        /\[citation:(\d+)\]/g,
        (_: string, index: string): CitationNode | '' => {
          const source = sourcesByIndex.get(Number(index))
          return source ? { type: 'citation', source } : ''
        },
      ],
      { ignore: ['linkReference'] }
    )
  }
  const raw = (node: Nodes) => input.slice(node.position?.start.offset, node.position?.end.offset)
  // 先处理子节点，再按需把当前节点换成若干节点
  const simplify = (node: Nodes): Nodes[] => {
    if ('children' in node) {
      ;(node as Parent).children = node.children.flatMap(simplify) as RootContent[]
    }
    switch (node.type) {
      case 'link':
        return disableLink ? node.children : [node]
      case 'delete': {
        // 解析器保证首尾定界符等长
        const delimiter = raw(node).match(/^~+/)?.[0] ?? ''
        return [text(delimiter), ...node.children, text(delimiter)]
      }
      case 'footnoteReference':
      case 'imageReference':
      case 'linkReference':
        return [text(raw(node))]
      case 'footnoteDefinition':
      case 'definition':
        return [{ type: 'paragraph', children: [text(raw(node))] }]
      default:
        return [node]
    }
  }
  simplify(ast)

  // 将正文里的 [附件名 p.10] / [附件名 pp.2–4] / [附件名 p.10, p.12] 转为紧凑右上角上标角标
  if (docFiles && docFiles.length > 0) {
    const fileIndexMap = new Map(docFiles.map((f, idx) => [f.id, idx + 1]))
    const multiDoc = docFiles.length > 1
    findAndReplace(
      ast,
      [
        /\[([^\[\]]+?)\s+pp?\.(\d+(?:\s*[-–—~]\s*\d+)?(?:\s*[,，、]\s*(?:pp?\.)?\d+(?:\s*[-–—~]\s*\d+)?)*)\]/gi,
        (fullMatch: string, fname: string, pagesExpr: string) => {
          const matchedFile = matchDocAttachment(fname, docFiles)
          if (!matchedFile) return fullMatch
          const docIdx = fileIndexMap.get(matchedFile.id) ?? 1
          const parts = pagesExpr
            .split(/[,，、]/)
            .map((s) => s.trim().replace(/^pp?\./i, ''))
            .filter(Boolean)
          const nodes: DocCitationNode[] = []
          for (const part of parts) {
            const rangeMatch = part.match(/^(\d+)(?:\s*[-–—~]\s*(\d+))?$/)
            if (!rangeMatch) continue
            const startPage = Number(rangeMatch[1])
            const endPage = rangeMatch[2] ? Number(rangeMatch[2]) : null
            if (
              startPage < 1 ||
              (matchedFile.pageCount > 0 && startPage > matchedFile.pageCount)
            ) {
              continue
            }
            const pageTag = endPage ? `p.${startPage}-${endPage}` : `p.${startPage}`
            nodes.push({
              type: 'docCitation',
              file: matchedFile,
              page: startPage,
              label: multiDoc ? `${docIdx}:${pageTag}` : pageTag,
            })
          }
          return nodes.length > 0 ? nodes : fullMatch
        },
      ],
      { ignore: ['code', 'inlineCode', 'math', 'inlineMath', 'link'] }
    )
  }

  return ast
}
