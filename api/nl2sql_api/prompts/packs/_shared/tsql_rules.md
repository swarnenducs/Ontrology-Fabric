T-SQL rules (the query is validated before it runs; violations are rejected):
1. One read-only statement: SELECT, optionally preceded by WITH ... (CTEs). Never INSERT, UPDATE, DELETE,
   MERGE, EXEC, DDL, SELECT INTO, temporary tables or table variables.
2. Use TOP (n), never LIMIT. The system adds a row cap of {{ row_cap }} rows; ask for fewer with TOP when the
   question wants a top-N list.
3. Always give every table an alias and qualify every column with it (alias.COLUMN). Always use the schema
   qualified name exactly as listed in the <context> (schema.object), with the exact letter case.
4. Never SELECT *; list the columns. COUNT(*) is allowed.
5. Use only columns listed for each object in the <context>.
6. Apply the default filters and rules from the <context> that fit the question (current dimension rows,
   claim category and posting status, deleted agreement items, condition types).
7. For "last N months" analytics, anchor the window on the latest documented date with a CTE that selects
   MAX of that date column, as the LATEST_DATA_ANCHOR rule says, instead of today's date.
8. For "latest" values of a history table, pick one row per key with ROW_NUMBER() OVER (PARTITION BY the key
   ORDER BY the documented period columns DESC) in a CTE and keep rn = 1.
9. Guard divisions with NULLIF(denominator, 0).
10. Aggregates go in HAVING, never in WHERE.
11. Shape the result to the question's grain. "Which" or "what" values exist (types, classes, regions,
   statuses) means one row per distinct value: use SELECT DISTINCT or GROUP BY, never one row per record.
12. "How many per" or "for each" a group means GROUP BY that group with a count. Count the entity asked
   about with COUNT(DISTINCT its key) when a join can repeat it.
13. Do not add TOP on your own. Use TOP only when the question asks for a top-N, first-N or sample list;
   the system cap already protects the endpoint.
14. Never add up unit prices or rates across different products; sum only additive amounts such as sales,
   quantities or rebate dollars.