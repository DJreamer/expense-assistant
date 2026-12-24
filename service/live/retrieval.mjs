// 使用临时 PGlite 实例执行真正的 pgvector 和 PostgreSQL 全文检索。
import { readFileSync } from 'node:fs'
import { PGlite } from '@electric-sql/pglite'
import { vector } from '@electric-sql/pglite-pgvector'

const read = path => readFileSync(new URL(path, import.meta.url), 'utf8')
export const docs = JSON.parse(read('data/chunks.json'))
export const questions = JSON.parse(read('data/questions.json'))
export const features = JSON.parse(read('data/features.json'))
const schema = read('schema.sql')
const denseSQL = read('dense.sql')
const lexicalSQL = read('lexical.sql')
const byID = new Map(docs.map(c => [c.chunk_id, c]))
const insert = `
  INSERT INTO policy_chunks
    (chunk_id, doc_id, version, page, valid_from, valid_to, kind, city, employee_role, body, segmented, embedding)
  VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12::vector)`

function checked(feature, text) {
  if (!feature || feature.text !== text) throw new Error('原文已变化，请重新编码')
  if (feature.vector.length !== 512 || !feature.vector.every(Number.isFinite) ||
      Math.abs(Math.hypot(...feature.vector) - 1) > 0.0001) throw new Error('需要 512 维归一化向量')
  if (!feature.terms.every(s => /^[a-z0-9]+$|^[\u4e00-\u9fff]{2,}$|^[未无不非]$/u.test(s))) {
    throw new Error('只允许预先分好的合法词项')
  }
  return feature
}

export async function openLab() {
  const db = await PGlite.create({extensions: {vector}})
  try {
    await db.exec(schema)
    await db.transaction(async tx => {
      for (const c of docs) {
        const f = checked(features.docs[c.chunk_id], c.text)
        await tx.query(insert, [c.chunk_id, c.doc_id, c.version, c.page, c.valid_from,
          c.valid_to, c.kind, c.city, c.role, c.text, f.terms.join(' '), JSON.stringify(f.vector)])
      }
    })
    return db
  } catch (e) {
    await db.close()
    throw e
  }
}

export async function cutExample(db) {
  const sql = `SELECT to_tsvector('simple', $1)::text AS tokens,
      to_tsvector('simple', $1) @@ plainto_tsquery('simple', '发票') AS hit`
  const rows = []
  for (const input of ['住宿发票', '住宿 发票']) {
    rows.push({input, ...(await db.query(sql, [input])).rows[0]})
  }
  return rows
}

export function label(id) {
  const c = byID.get(id)
  if (c.kind === 'limit') return c.city + ' · ' + c.role + ' · ' + c.amount_yuan + '元/人/晚'
  return c.article
}

export function combine(dense, lexical) {
  // 这里只按 chunk_id 去重并保留两个原始名次。数组顺序没有最终排名含义。
  const candidates = new Map()
  for (const [route, rows] of [['dense',dense], ['lexical',lexical]]) {
    rows.forEach((r, i) => {
      if (!candidates.has(r.chunk_id)) {
        candidates.set(r.chunk_id, {chunk_id:r.chunk_id, dense:null, lexical:null})
      }
      candidates.get(r.chunk_id)[route] = i+1
    })
  }
  return Array.from(candidates.values()).sort((a,b)=>a.chunk_id.localeCompare(b.chunk_id))
}

export async function retrieve(db, q, k=3) {
  const day = q.night
  if (typeof day !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(day) ||
      !Number.isFinite(Date.parse(day)) || new Date(day).toISOString().slice(0,10)!==day) {
    throw new Error('请提供有效的住宿日期 YYYY-MM-DD')
  }
  if (!Number.isInteger(k) || k < 1 || k > 22) throw new Error('每路条数应在 1 至 22 之间')
  const f = checked(q.features ?? features.queries[q.id], q.question)
  const terms = Array.from(new Set(f.terms))
  const filter = ['TRAVEL', day, q.city || null, q.role || null]
  const dense = (await db.query(denseSQL, [...filter, JSON.stringify(f.vector), k])).rows
  const lexical = terms.length ?
    (await db.query(lexicalSQL, [...filter, terms.join(' | '), k])).rows : []
  return {id:q.id, question:q.question, night:q.night, city:q.city, role:q.role, terms,
    dense, lexical, candidates:combine(dense, lexical)}
}
