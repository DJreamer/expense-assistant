-- $1 至 $4 同 dense.sql，$5 是校验过的词项用 | 拼成的查询，$6 每路条数
WITH q AS (SELECT to_tsquery('simple', $5) AS query)
SELECT chunk_id, version, page, ts_rank_cd(search_vec, q.query) AS score
FROM policy_chunks CROSS JOIN q
WHERE doc_id = $1
  AND valid_from <= $2::date AND (valid_to IS NULL OR $2::date < valid_to)
  AND (kind = 'clause' OR (
       ($3::text IS NULL OR city = $3)
       AND ($4::text IS NULL OR employee_role = $4)))
  AND search_vec @@ q.query
ORDER BY score DESC, chunk_id ASC
LIMIT $6;
