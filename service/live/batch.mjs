import {readFileSync} from 'node:fs'
import {openLab,retrieve} from './retrieval.mjs'
const queries=JSON.parse(readFileSync(0,'utf8'))
const db=await openLab()
try {
  const snapshot=[]
  for (const q of queries) snapshot.push(await retrieve(db,q,8))
  process.stdout.write(JSON.stringify(snapshot))
} finally {await db.close()}
