-- $1 制度编号，$2 住宿夜开始日期，$3 城市，$4 岗位，$5 问题向量，$6 每路条数
SELECT chunk_id, version, page, 1 - (embedding <=> $5::vector) AS score
FROM policy_chunks
WHERE doc_id = $1
  AND valid_from <= $2::date AND (valid_to IS NULL OR $2::date < valid_to)
  AND (kind = 'clause' OR (
       ($3::text IS NULL OR city = $3)
       AND ($4::text IS NULL OR employee_role = $4)))
ORDER BY embedding <=> $5::vector ASC, chunk_id ASC
LIMIT $6;
