# Fabric Gold Layer Enterprise Ontology

```yaml
ontology:
  name: Fabric_Gold_Layer_Enterprise_Ontology
  version: "1.0"
  domain: "Agreement, customer, product, claims, pricing, cost, market benchmark, CPQ and ML pricing"
  purpose: "Semantic grounding layer for translating business-language questions into documented Microsoft Fabric Gold Layer entities, attributes, joins, filters, metrics, views and procedures."
  evidence_policy:
    rule: "Use only physical objects, columns, joins, filters, calculations and coded meanings explicitly documented in Fabric_Tables_Definition.xlsx."
    requirements:
      - "Never invent a table, view, procedure, column, relationship, datatype, code meaning, filter, calculation or grain."
      - "A semantic synonym may map to a documented object, but it must not imply an undocumented physical field."
      - "If the requested concept has no documented mapping, return NOT_DOCUMENTED and request metadata clarification."
      - "Treat relationships as logical joins documented in the workbook, not as proof of enforced database foreign-key constraints."
      - "Prefer curated views for questions exactly matching a view's documented purpose; otherwise use the documented base tables and joins."

  # ==========================================
  # ENTITIES
  # ==========================================
  entities:
    - name: AgreementException
      table_name: dbo.dim_agreement_exception
      entity_type: dimension
      description: "Agreement numbers and sales organizations excluded from selected agreement logic."
      primary_key: NOT_DOCUMENTED
      business_key: [AGREEMENT_NUM, SALES_ORG]
      attributes:
        - {name: agreement_number, column: AGREEMENT_NUM, type: bigint}
        - {name: sales_organization, column: SALES_ORG, type: varchar(10)}

    - name: Agreement
      table_name: dbo.dim_agreement_header
      entity_type: dimension
      description: "Agreement or contract master."
      primary_key: AGREEMENT_KEY
      business_key: AGREEMENT_NUM
      default_filter: "IS_CURRENT = 'Y'"
      synonyms: ["contract", "agreement header", "pricing agreement"]
      attributes:
        - {name: agreement_key, column: AGREEMENT_KEY, type: bigint}
        - {name: agreement_header_id, column: AGREEMENT_HDR_ID, type: varchar(50)}
        - {name: agreement_number, column: AGREEMENT_NUM, type: varchar(10), synonyms: ["contract number"]}
        - {name: description, column: AGREEMENT_DESC, type: varchar(40), synonyms: ["agreement name", "contract name"]}
        - {name: extended_description, column: AGREEMENT_EXT_DESC, type: varchar(40)}
        - {name: control_number, column: AGREEMENT_CONTROL_NUM, type: varchar(30)}
        - {name: company_code, column: AGREEMENT_COMPANY_CD, type: varchar(4)}
        - {name: currency, column: AGREEMENT_CURRENCY, type: varchar(5)}
        - {name: group_code, column: AGREEMENT_GRP_CD, type: varchar(2)}
        - {name: group_description, column: AGREEMENT_GRP_DESC, type: varchar(40)}
        - {name: subgroup_code, column: AGREEMENT_SUB_GRP_CD, type: varchar(2)}
        - {name: reason_code, column: AGREEMENT_REASON_CD, type: varchar(2)}
        - {name: reason_description, column: AGREEMENT_REASON_DESC, type: varchar(30)}
        - {name: tactic_code, column: AGREEMENT_TACTIC_CD, type: varchar(4)}
        - {name: tactic_description, column: AGREEMENT_TACTIC_DESC, type: varchar(40)}
        - {name: type_code, column: AGREEMENT_TYPE_CD, type: varchar(4)}
        - {name: type_description, column: AGREEMENT_TYPE_DESC, type: varchar(40)}
        - {name: release_status, column: AGREEMENT_RELEASE_STATUS, type: varchar(1)}
        - {name: sales_organization, column: AGREEMENT_SALES_ORG, type: varchar(4)}
        - {name: mass_reference, column: AGREEMENT_MASS_REF, type: varchar(16)}
        - {name: valid_from, column: AGREEMENT_VALID_FROM_DT, type: date}
        - {name: valid_to, column: AGREEMENT_VALID_TO_DT, type: date}
        - {name: region, column: REGION_NAME, type: varchar(60)}
        - {name: effective_from, column: EFFECTIVE_FROM_DT, type: date}
        - {name: effective_to, column: EFFECTIVE_TO_DT, type: date}
        - {name: is_current, column: IS_CURRENT, type: varchar(1)}

    - name: AgreementPartner
      table_name: dbo.dim_agreement_partner
      entity_type: dimension
      description: "Partner/customer assignments associated with an agreement."
      primary_key: AGREEMENT_PARTNER_KEY
      business_key: AGREEMENT_PARTNER_ID
      attributes:
        - {name: agreement_number, column: AGREEMENT_NUM, type: varchar(10)}
        - {name: partner_customer_number, column: AGREEMENT_PARTNER_CUSTOMER_NUM, type: varchar(10)}
        - {name: partner_function, column: AGREEMENT_PARTNER_FUNCTION, type: varchar(2)}
        - {name: valid_from, column: AGREEMENT_PARTNER_VALID_FROM_DT, type: date}
        - {name: valid_to, column: AGREEMENT_PARTNER_VALID_TO_DT, type: date}
        - {name: region, column: REGION_NAME, type: varchar(60)}

    - name: Customer
      table_name: dbo.dim_customer
      entity_type: dimension
      description: "Customer or account master attributes."
      primary_key: CUSTOMER_KEY
      business_key: CUSTOMER_NUM
      default_filter: "IS_CURRENT = 'Y'"
      synonyms: ["account", "customer account", "bill-to customer", "ship-to customer"]
      attributes:
        - {name: customer_number, column: CUSTOMER_NUM, type: varchar(10)}
        - {name: customer_id, column: CUSTOMER_ID, type: varchar(30)}
        - {name: customer_name_1, column: CUSTOMER_NAME1, type: varchar(120)}
        - {name: customer_name_2, column: CUSTOMER_NAME2, type: varchar(120)}
        - {name: description, column: CUSTOMER_DESC, type: varchar(100)}
        - {name: account_group, column: CUSTOMER_ACCOUNT_GROUP, type: varchar(4)}
        - {name: condition_group_1, column: CUSTOMER_CONDITION_GROUP_1, type: varchar(2)}
        - {name: condition_group_2, column: CUSTOMER_CONDITION_GROUP_2, type: varchar(2)}
        - {name: condition_group_3, column: CUSTOMER_CONDITION_GROUP_3, type: varchar(2)}
        - {name: country, column: CUSTOMER_COUNTRY, type: varchar(3)}
        - {name: country_description, column: COUNTRY_SHORT_DESC, type: varchar(100)}
        - {name: street, column: CUSTOMER_STREET, type: varchar(120)}
        - {name: city, column: CUSTOMER_CITY, type: varchar(100)}
        - {name: district, column: CUSTOMER_DISTRICT, type: varchar(100)}
        - {name: region_or_state, column: CUSTOMER_REGION, type: varchar(3)}
        - {name: postal_code, column: CUSTOMER_POSTAL_CD, type: varchar(15)}
        - {name: telephone, column: CUSTOMER_TELEPHONE, type: varchar(16)}
        - {name: language, column: CUSTOMER_LANG, type: varchar(2)}
        - {name: effective_from, column: EFFECTIVE_FROM_DT, type: date}
        - {name: effective_to, column: EFFECTIVE_TO_DT, type: date}
        - {name: is_current, column: IS_CURRENT, type: varchar(1)}
        - {name: region, column: REGION_NAME, type: varchar(60)}

    - name: Membership
      table_name: dbo.dim_membership
      entity_type: dimension_bridge
      description: "Customer, trade organization, GPO and membership relationships."
      primary_key: MEMBERSHIP_KEY
      business_key: MEMBERSHIP_ID
      default_filter: "IS_CURRENT = 'Y'"
      synonyms: ["membership", "GPO membership", "trade organization relationship", "class of trade membership"]
      attributes:
        - {name: customer_number, column: CUSTOMER_NUM, type: varchar(10)}
        - {name: trade_organization, column: TRADE_ORG, type: varchar(10), synonyms: ["trade org"]}
        - {name: membership_description, column: CUSTOMER_MEMBERSHIP_DESC, type: varchar(30), synonyms: ["entity type"]}
        - {name: class_of_trade, column: MEM_CLASS_OF_TRADE, type: varchar(2), synonyms: ["COT"]}
        - {name: gpo_id, column: MEM_GPO_ID, type: varchar(10)}
        - {name: dhc_id, column: MEM_DHC_ID, type: varchar(10)}
        - {name: membership_type, column: MEM_TYPE, type: varchar(4)}
        - {name: membership_tier, column: MEM_TIER, type: varchar(10)}
        - {name: sales_organization, column: MEM_SALES_ORG, type: varchar(4)}
        - {name: effective_start, column: MEM_EFF_START_DT, type: date}
        - {name: effective_end, column: MEM_EFF_END_DT, type: date}
        - {name: valid_from, column: MEM_VALID_FROM_DT, type: date}
        - {name: valid_to, column: MEM_VALID_TO_DT, type: date}
        - {name: is_current, column: IS_CURRENT, type: varchar(1)}

    - name: Product
      table_name: dbo.dim_product
      entity_type: dimension
      description: "Product master, hierarchy and unit-of-measure attributes."
      primary_key: PRODUCT_KEY
      business_key: PROD_NUM
      synonyms: ["product", "SKU", "material", "item"]
      attributes:
        - {name: product_number, column: PROD_NUM, type: varchar(180), synonyms: ["SKU number", "material number"]}
        - {name: product_id, column: PROD_ID, type: varchar(150)}
        - {name: product_description, column: PROD_DESC, type: varchar(100)}
        - {name: alternate_description, column: PROD_ALT_DESC, type: varchar(100)}
        - {name: icc_code, column: PROD_ICC_CODE, type: varchar(100)}
        - {name: status, column: PROD_STATUS, type: varchar(40)}
        - {name: hierarchy, column: PROD_HIERARCHY, type: varchar(99)}
        - {name: franchise_code, column: PROD_MAJOR_GRP_CD, type: varchar(40), synonyms: ["major product group", "product family code"]}
        - {name: franchise_description, column: PROD_MAJOR_GRP_DESC, type: varchar(150), synonyms: ["franchise", "product family"]}
        - {name: product_group_code, column: PROD_GRP_CD, type: varchar(40)}
        - {name: product_group_description, column: PROD_GRP_DESC, type: varchar(90)}
        - {name: product_subgroup_code, column: PROD_SUB_GRP_CD, type: varchar(40)}
        - {name: product_subgroup_description, column: PROD_SUB_GRP_DESC, type: varchar(150)}
        - {name: product_detail_group_code, column: PROD_DETAIL_GRP_CD, type: varchar(40)}
        - {name: product_detail_group_description, column: PROD_DETAIL_GRP_DESC, type: varchar(500)}
        - {name: base_uom, column: PROD_UOM, type: varchar(40)}
        - {name: each_per_uom, column: PROD_EACH_PER_UOM, type: decimal(18,6)}
        - {name: uom_per_case, column: PROD_UOM_PER_CASE, type: decimal(18,6)}
        - {name: sales_organization, column: PROD_SALES_ORG, type: varchar(100)}
        - {name: distribution_channel, column: PROD_DIST_CHANNEL, type: varchar(40)}
        - {name: creation_date, column: PROD_REC_CREATION_DT, type: date}
        - {name: effective_from, column: EFFECTIVE_FROM_DT, type: date}
        - {name: effective_to, column: EFFECTIVE_TO_DT, type: date}
        - {name: is_current, column: IS_CURRENT, type: varchar(1)}

    - name: ProductCost
      table_name: dbo.dim_product_cost_cogs
      entity_type: dimension_snapshot
      description: "Product cost and COGS history by product, valuation area and fiscal period."
      primary_key: PRODUCT_COST_KEY
      business_key: PROD_COST_ID
      attributes:
        - {name: product_number, column: PROD_NUM, type: varchar(50)}
        - {name: valuation_area, column: PROD_VALUATION_AREA, type: varchar(50), synonyms: ["plant"]}
        - {name: fiscal_period, column: PROD_FISCAL_PERIOD, type: int}
        - {name: current_period, column: PROD_CURRENT_PERIOD, type: int}
        - {name: price_control, column: PROD_PRICE_CONTROL, type: varchar(50)}
        - {name: standard_price, column: PROD_STANDARD_PRICE, type: varchar(50)}
        - {name: moving_average_price, column: PROD_MOVING_AVG_PRICE, type: varchar(50)}
        - {name: derived_cost_per_each, column: PROD_COST_DERIVED_EA, type: decimal(18,6), synonyms: ["COGS per EA", "unit cost"]}
        - {name: derived_cost_per_unit, column: PROD_COST_DERIVED_UNIT, type: decimal(18,6)}
        - {name: price_unit, column: PROD_PRICE_UNIT, type: decimal(18,6)}

    - name: PriceList
      table_name: dbo.dim_price_list
      entity_type: pricing_reference
      description: "Product base and list price records by condition type, sales organization and validity period."
      primary_key: PRICE_LIST_KEY
      business_key: PRICE_LIST_ID
      attributes:
        - {name: product_number, column: PROD_NUM, type: varchar(18)}
        - {name: condition_type, column: PROD_CONDITION_TYPE, type: varchar(4)}
        - {name: list_price, column: PROD_LIST_PRICE, type: decimal(18,6)}
        - {name: base_price, column: PROD_BASE_PRICE, type: decimal(18,6)}
        - {name: derived_each_list_price, column: PROD_DERIVED_EA_LIST_PRICE, type: decimal(18,6)}
        - {name: derived_each_base_price, column: PROD_DERIVED_EA_BASE_PRICE, type: decimal(18,6)}
        - {name: condition_unit, column: PROD_CONDITION_UNIT, type: varchar(3)}
        - {name: currency, column: PROD_CURRENCY, type: varchar(5)}
        - {name: sales_organization, column: PROD_SALES_ORG, type: varchar(4)}
        - {name: distribution_channel, column: PROD_DIST_CHANNEL, type: varchar(2)}
        - {name: valid_from, column: PROD_VALID_FROM_DT, type: date}
        - {name: valid_to, column: PROD_VALID_TO_DT, type: date}

    - name: AgreementItem
      table_name: dbo.fact_agreement_item
      entity_type: fact
      description: "Agreement-product pricing and condition fact. Its business meaning changes by CONDITION_TYPE."
      primary_key: AGREEMENT_ITEM_KEY
      grain: "Documented at agreement condition/item level; product and customer applicability depend on CONDITION_TYPE."
      synonyms: ["agreement product", "contract price line", "agreement condition"]
      attributes:
        - {name: agreement_number, column: AGREEMENT_NUM, type: varchar(10)}
        - {name: agreement_product_number, column: AGREEMENT_PROD_NUM, type: varchar(18)}
        - {name: customer_or_trade_org_number, column: CUSTOMER_NUM, type: varchar(10)}
        - {name: condition_type, column: CONDITION_TYPE, type: varchar(4)}
        - {name: agreement_amount, column: AGREEMENT_AMOUNT, type: decimal(18,6)}
        - {name: agreement_price_per_each, column: AGREEMENT_DERIVED_EA_AMOUNT, type: decimal(18,6), synonyms: ["contract price", "agreement EA price"]}
        - {name: agreement_quantity, column: AGREEMENT_QUANTITY, type: decimal(18,6)}
        - {name: sales_commitment, column: AGREEMENT_SALES_COMMITMENT, type: decimal(18,6)}
        - {name: market_share, column: AGREEMENT_MARKET_SHARE, type: varchar(3)}
        - {name: class_of_trade_condition, column: AGREEMENT_CONDITION_GROUP_1, type: varchar(2)}
        - {name: contract_type, column: AGREEMENT_CONTRACT_TYPE, type: varchar(4)}
        - {name: contract_description, column: AGREEMENT_CONTRACT_DESC, type: varchar(40)}
        - {name: deletion_indicator, column: AGREEMENT_DEL_IND, type: varchar(2)}
        - {name: agreement_uom, column: AGREEMENT_UOM, type: varchar(3)}
        - {name: valid_from, column: AGREEMENT_VALID_FROM_DT, type: date}
        - {name: valid_to, column: AGREEMENT_VALID_TO_DT, type: date}
        - {name: sales_organization, column: AGREEMENT_SALES_ORG, type: varchar(4)}

    - name: Claim
      table_name: dbo.fact_claims
      entity_type: fact
      description: "Actual claims and sales transaction fact."
      primary_key: CLAIMS_KEY
      grain: "Claim transaction/line, supported by CLAIM_NUM and CLAIM_ITEM."
      synonyms: ["sales transaction", "claim line", "actual sales", "purchase activity"]
      attributes:
        - {name: claim_number, column: CLAIM_NUM, type: varchar(10)}
        - {name: claim_item, column: CLAIM_ITEM, type: varchar(10)}
        - {name: finalized_agreement, column: CLAIM_FINALISED_AGREEMENT, type: varchar(10)}
        - {name: original_agreement, column: CLAIM_ORIGINAL_AGREEMENT, type: varchar(30)}
        - {name: product_number, column: CLAIM_PROD_NUM, type: varchar(18)}
        - {name: bill_to_customer, column: CLAIM_BILL_TO_CUSTOMER, type: varchar(10)}
        - {name: ship_to_customer, column: CLAIM_SHIP_TO_CUSTOMER, type: varchar(10)}
        - {name: sold_to_party, column: CLAIM_SOLD_TO_PARTY, type: varchar(10)}
        - {name: distributor, column: AGREEMENT_REQUESTED_BY_DIST, type: varchar(30)}
        - {name: submitted_by, column: CLAIM_SUBMITTED_BY, type: varchar(100)}
        - {name: pricing_date, column: CLAIM_PRICING_DT, type: date}
        - {name: billing_date, column: CLAIM_BILLING_DT, type: date}
        - {name: posting_status, column: CLAIM_POSTING_STATUS, type: varchar(1)}
        - {name: category, column: CLAIM_CATEGORY, type: varchar(1)}
        - {name: derived_each_quantity, column: CLAIM_DERIVED_EA_QTY, type: decimal(18,6)}
        - {name: quantity, column: CLAIM_QUANTITY, type: decimal(18,6)}
        - {name: net_price, column: CLAIM_NET_PRICE, type: decimal(18,6)}
        - {name: subtotal_1, column: CLAIM_SUB_TOTAL_1, type: decimal(18,6)}
        - {name: subtotal_2, column: CLAIM_SUB_TOTAL_2, type: decimal(18,6), synonyms: ["revenue", "sell-in value"]}
        - {name: total_amount, column: CLAIM_TOTAL_AMOUNT, type: decimal(18,6)}
        - {name: plant_id, column: CLAIM_PLANT_ID, type: varchar(4)}
        - {name: sales_organization, column: CLAIM_SALES_ORG, type: varchar(4)}
        - {name: original_claim_document, column: ORIGINAL_CLAIM_DOCUMENT, type: varchar(20)}
        - {name: original_claim_line_item, column: ORIGINAL_CLAIM_LINE_ITEM, type: varchar(10)}

    - name: MarketBenchmark
      table_name: dbo.gld_clarivate_usdrg_summary
      entity_type: aggregate_fact
      description: "Clarivate market, competitor, manufacturer, product, revenue, units and ASP summary."
      primary_key: CLARIVATE_USDRG_ID
      attributes:
        - {name: year, column: YEAR, type: varchar(4)}
        - {name: month, column: MONTH, type: varchar(2)}
        - {name: quarter, column: QUARTER, type: varchar(2)}
        - {name: class_of_trade_group, column: CLASS_OF_TRADE_GRP, type: varchar(60)}
        - {name: manufacturer, column: MANUFACTURER_DESC, type: varchar(60)}
        - {name: competitor_product_id, column: PROD_ID, type: varchar(50)}
        - {name: competitor_product_description, column: PROD_DESC, type: varchar(155)}
        - {name: unspsc_code, column: UNSPSC_CODE, type: numeric(10,0)}
        - {name: revenue, column: REVENUE, type: decimal(18,6)}
        - {name: units, column: UNITS, type: decimal(18,6)}
        - {name: average_selling_price, column: ASP, type: decimal(18,6), synonyms: ["competitor ASP", "market ASP"]}
        - {name: market, column: MARKET, type: varchar(60)}
        - {name: market_channel, column: MARKET_CHANNEL, type: varchar(20)}
        - {name: sales_organization, column: SALES_ORG, type: varchar(10)}

  # ==========================================
  # CONDITION TYPE SEMANTICS
  # ==========================================
  condition_types:
    - {code: ZBPR, meaning: "Agreement Product Price", entity: AgreementItem, price_column: AGREEMENT_DERIVED_EA_AMOUNT}
    - {code: ZBGP, meaning: "Membership", entity: AgreementItem, customer_column: CUSTOMER_NUM, join_target: dbo.dim_membership.TRADE_ORG}
    - {code: ZBDT, meaning: "Eligible Distributor", entity: AgreementItem, distributor_column: CUSTOMER_NUM}
    - {code: ZBCT, meaning: "Eligible Class of Trade", entity: AgreementItem, cot_column: AGREEMENT_CONDITION_GROUP_1}
    - {code: ZBRP, meaning: "Rebate percent", entity: AgreementItem, documented_formula: "AGREEMENT_AMOUNT / 10.0 in agreement rebate/admin-fee logic"}
    - {code: ZBTR, meaning: "Admin fee percent", entity: AgreementItem, documented_formula: "AGREEMENT_AMOUNT"}
    - {code: ZBIP, meaning: "List price", entity: PriceList, price_column: PROD_DERIVED_EA_LIST_PRICE}
    - {code: ZBBP, meaning: "Base price", entity: PriceList, price_column: PROD_DERIVED_EA_BASE_PRICE}

  # ==========================================
  # RELATIONSHIPS AND JOIN PATHS
  # ==========================================
  relationships:
    - name: agreement_has_partners
      source_entity: Agreement
      target_entity: AgreementPartner
      relationship_type: one_to_many
      join_condition: "dbo.dim_agreement_header.AGREEMENT_NUM = dbo.dim_agreement_partner.AGREEMENT_NUM"

    - name: agreement_has_condition_items
      source_entity: Agreement
      target_entity: AgreementItem
      relationship_type: one_to_many
      join_condition: "dbo.dim_agreement_header.AGREEMENT_NUM = dbo.fact_agreement_item.AGREEMENT_NUM"

    - name: agreement_item_references_product
      source_entity: AgreementItem
      target_entity: Product
      relationship_type: many_to_one
      join_condition: "dbo.fact_agreement_item.AGREEMENT_PROD_NUM = dbo.dim_product.PROD_NUM"

    - name: agreement_membership_condition_references_trade_org
      source_entity: AgreementItem
      target_entity: Membership
      relationship_type: many_to_many_bridge
      join_condition: "dbo.fact_agreement_item.CUSTOMER_NUM = dbo.dim_membership.TRADE_ORG"
      filter: "dbo.fact_agreement_item.CONDITION_TYPE = 'ZBGP'"

    - name: membership_references_customer
      source_entity: Membership
      target_entity: Customer
      relationship_type: many_to_one
      join_conditions:
        - "dbo.dim_membership.CUSTOMER_NUM = dbo.dim_customer.CUSTOMER_NUM"
        - "dbo.dim_membership.TRADE_ORG = dbo.dim_customer.CUSTOMER_NUM for trade-organization enrichment"

    - name: claim_references_agreement
      source_entity: Claim
      target_entity: Agreement
      relationship_type: many_to_one
      join_condition: "dbo.fact_claims.CLAIM_FINALISED_AGREEMENT = dbo.dim_agreement_header.AGREEMENT_NUM"

    - name: claim_references_product
      source_entity: Claim
      target_entity: Product
      relationship_type: many_to_one
      join_condition: "dbo.fact_claims.CLAIM_PROD_NUM = dbo.dim_product.PROD_NUM"
      optional_sales_org_condition: "dbo.fact_claims.CLAIM_SALES_ORG = dbo.dim_product.PROD_SALES_ORG when documented by the selected view"

    - name: claim_references_bill_to_customer
      source_entity: Claim
      target_entity: Customer
      relationship_type: many_to_one
      join_condition: "dbo.fact_claims.CLAIM_BILL_TO_CUSTOMER = dbo.dim_customer.CUSTOMER_NUM"

    - name: product_has_price_list
      source_entity: Product
      target_entity: PriceList
      relationship_type: one_to_many
      join_condition: "dbo.dim_product.PROD_NUM = dbo.dim_price_list.PROD_NUM"

    - name: product_has_cost_history
      source_entity: Product
      target_entity: ProductCost
      relationship_type: one_to_many
      join_condition: "dbo.dim_product.PROD_NUM = dbo.dim_product_cost_cogs.PROD_NUM"

    - name: claim_uses_product_cost_by_plant
      source_entity: Claim
      target_entity: ProductCost
      relationship_type: many_to_one_temporal_or_latest
      join_condition: "dbo.fact_claims.CLAIM_PROD_NUM = dbo.dim_product_cost_cogs.PROD_NUM AND dbo.fact_claims.CLAIM_PLANT_ID = dbo.dim_product_cost_cogs.PROD_VALUATION_AREA"

    - name: product_maps_to_clarivate_product
      source_entity: Product
      target_entity: MarketBenchmark
      relationship_type: logical_mapping
      join_condition: "dbo.dim_product.PROD_ICC_CODE = dbo.gld_clarivate_usdrg_summary.PROD_ID"
      evidence_scope: "Documented in dbo.vw_product_competitor_discount_analysis"

  canonical_join_paths:
    - name: agreement_to_end_customer
      path:
        - "Agreement.AGREEMENT_NUM = AgreementItem.AGREEMENT_NUM"
        - "AgreementItem.CONDITION_TYPE = 'ZBGP'"
        - "AgreementItem.CUSTOMER_NUM = Membership.TRADE_ORG"
        - "Membership.CUSTOMER_NUM = Customer.CUSTOMER_NUM"
      filters: ["Membership.IS_CURRENT = 'Y'", "Customer.IS_CURRENT = 'Y'"]

    - name: agreement_product_actuals
      path:
        - "AgreementItem.AGREEMENT_NUM = Claim.CLAIM_FINALISED_AGREEMENT"
        - "AgreementItem.AGREEMENT_PROD_NUM = Claim.CLAIM_PROD_NUM"
      agreement_item_filter: "CONDITION_TYPE = 'ZBPR'"

    - name: customer_product_sales
      path:
        - "Claim.CLAIM_BILL_TO_CUSTOMER = Customer.CUSTOMER_NUM"
        - "Claim.CLAIM_PROD_NUM = Product.PROD_NUM"
      filters: ["Customer.IS_CURRENT = 'Y'", "Product.IS_CURRENT = 'Y'"]

    - name: product_price_cost_benchmark
      path:
        - "Product.PROD_NUM = PriceList.PROD_NUM"
        - "Product.PROD_NUM = ProductCost.PROD_NUM"
        - "Product.PROD_ICC_CODE = MarketBenchmark.PROD_ID"

  # ==========================================
  # BUSINESS LOGIC AND METRICS
  # ==========================================
  metrics:
    - name: last_12_months_revenue
      formula: "SUM(dbo.fact_claims.CLAIM_SUB_TOTAL_2)"
      filter: "CLAIM_POSTING_STATUS = '2' AND ISNULL(CLAIM_CATEGORY,'') <> 'C' AND CLAIM_PRICING_DT >= DATEADD(MONTH,-12,MAX(CLAIM_PRICING_DT)) AND CLAIM_PRICING_DT <= MAX(CLAIM_PRICING_DT)"
      grain: "Depends on grouping, commonly customer, agreement or agreement-product"
      semantic_note: "Prefer the latest available claim date as the anchor when the curated view does so."

    - name: actual_ea_quantity
      formula: "SUM(dbo.fact_claims.CLAIM_DERIVED_EA_QTY)"
      filters: ["CLAIM_POSTING_STATUS = '2' where required", "ISNULL(CLAIM_CATEGORY,'') <> 'C' where revenue/actual-sales logic excludes resubmitted category C"]

    - name: realized_asp_per_ea
      formula: "SUM(CLAIM_SUB_TOTAL_2) / NULLIF(SUM(CLAIM_DERIVED_EA_QTY),0)"
      description: "Revenue-weighted actual selling price per each."

    - name: agreement_product_price_per_ea
      formula: "dbo.fact_agreement_item.AGREEMENT_DERIVED_EA_AMOUNT"
      filter: "CONDITION_TYPE = 'ZBPR'"

    - name: list_price_per_ea
      formula: "dbo.dim_price_list.PROD_DERIVED_EA_LIST_PRICE"
      filter: "PROD_CONDITION_TYPE = 'ZBIP'"

    - name: base_price_per_ea
      formula: "dbo.dim_price_list.PROD_DERIVED_EA_BASE_PRICE"
      filter: "PROD_CONDITION_TYPE = 'ZBBP'"

    - name: base_6_price_per_ea
      preferred_view: dbo.vw_base6_price
      formula: "Latest ZBPR AGREEMENT_DERIVED_EA_AMOUNT where agreement description is 'BASE LEVEL 6'"

    - name: product_cost_per_ea
      formula: "Latest dbo.dim_product_cost_cogs.PROD_COST_DERIVED_EA by product and valuation area using fiscal/current period ordering"

    - name: gross_profit
      formula: "Net Sales - Product Cost"
      documented_implementation: "SUM(CLAIM_SUB_TOTAL_2) - SUM(CLAIM_DERIVED_EA_QTY * PROD_COST_DERIVED_EA)"

    - name: gross_margin_percent
      formula: "(Net Sales - Product Cost) / NULLIF(Net Sales,0) * 100"

    - name: agreement_compliance_percent
      formula: "Actual Revenue / NULLIF(Expected Revenue,0) * 100"
      curated_views: [dbo.vw_AgentView_ComplianceShortfall_ByProduct, dbo.vw_AgentView_ComplianceShortfall_PriceOffse]

    - name: revenue_shortfall
      formula: "Expected Revenue - Actual Revenue"

    - name: account_family_share
      formula: "Family Revenue / NULLIF(Customer Total Revenue,0)"
      preferred_view: dbo.vw_account_family_peer_penetration_agent

    - name: peer_penetration_gap
      formula: "Account Family Share - Peer Average Share"
      preferred_view: dbo.vw_account_family_peer_penetration_agent
      status_logic:
        - "PEER_CUSTOMER_COUNT < 3 => INSUFFICIENT_PEERS"
        - "gap <= -0.15 => SIGNIFICANTLY_BELOW_PEERS"
        - "gap <= -0.05 => BELOW_PEERS"
        - "gap >= 0.05 => ABOVE_PEERS"
        - "otherwise => ALIGNED_WITH_PEERS"

    - name: agreement_rebate_percent
      formula: "MAX(CASE WHEN CONDITION_TYPE='ZBRP' THEN AGREEMENT_AMOUNT / 10.0 END)"
      exclusion: "ISNULL(AGREEMENT_DEL_IND,'') <> 'X'"

    - name: agreement_admin_fee_percent
      formula: "MAX(CASE WHEN CONDITION_TYPE='ZBTR' THEN AGREEMENT_AMOUNT END)"
      exclusion: "ISNULL(AGREEMENT_DEL_IND,'') <> 'X'"

    - name: discount_percent_vs_list
      formula: "(List Price EA - Realized ASP EA) / NULLIF(List Price EA,0)"
      preferred_view: dbo.vw_discount_behaviour_agent
      tiers:
        - ">= 0.40 => Deep"
        - ">= 0.25 => High"
        - ">= 0.10 => Moderate"
        - "otherwise => Low"

    - name: normalized_revenue
      formula: "SUM(12-month purchased quantity by customer/product * current agreement ZBPR EA price)"
      preferred_view: dbo.vw_customer_revenue

    - name: target_price
      formula: "0.60 * Median Peer Price + 0.20 * Average Peer Price + 0.20 * P75 Peer Price"
      source_procedure: dbo.usp_Segmentation_DynamicCohort

    - name: corridor_lower_price
      formula: "P25 peer agreement EA price"
      source_procedure: dbo.usp_Segmentation_DynamicCohort

    - name: corridor_upper_price
      formula: "P75 peer agreement EA price"
      source_procedure: dbo.usp_Segmentation_DynamicCohort

    - name: walkaway_price
      formula: "Median benchmark agreement EA price for matched segments and product"
      line_value_formula: "Median benchmark price * proposed quantity"
      source_procedure: dbo.usp_CPQ_WalkAwayPrice

    - name: estimated_price_elasticity
      formula: "Quantity Change Ratio / Target Price Change Ratio"
      safeguard: "NULL when ABS(Target Price Change Ratio) < 0.005"
      source_procedure: dbo.usp_Segmentation_DynamicCohort

  # ==========================================
  # CURATED SEMANTIC OBJECTS
  # ==========================================
  curated_views:
    agreement_and_customer:
      - {view: dbo.vw_agreement_contract_search, purpose: "Agreement search with legal entity, address, membership count, commitment, franchise, COT, 12-month revenue, fees, rebate and entity type."}
      - {view: dbo.vw_agreement_membership, purpose: "Agreement-to-customer membership bridge through ZBGP and active membership."}
      - {view: dbo.vw_customer_selection, purpose: "Customer selection with membership, agreement, utilized agreement and historical revenue."}
      - {view: dbo.vw_customer_search, purpose: "Customer and agreement search with trade organization and class of trade."}
      - {view: dbo.vw_contracts_expiring_next_quarter, purpose: "Current agreements expiring in the next calendar quarter."}
      - {view: dbo.vw_region_renewal_timeliness, purpose: "Agreement expiry and renewal timeliness classification by region."}
    product_price_cost:
      - {view: dbo.vw_product_master, purpose: "USCO product master enriched with latest product cost, list price and Base-6 fallback price."}
      - {view: dbo.vw_price_list, purpose: "Combined ZBIP list price and ZBBP base price view."}
      - {view: dbo.vw_product_cost_cogs, purpose: "Latest product cost by product and valuation area."}
      - {view: dbo.vw_base6_price, purpose: "Latest Base Level 6 product price."}
      - {view: dbo.vw_product_pricing_reference, purpose: "Product hierarchy, EA price and UOM conversion reference."}
    sales_and_revenue:
      - {view: dbo.VW_CLAIMS_12_MONTHS, purpose: "Claims in the preceding 12 calendar months excluding category C."}
      - {view: dbo.vw_customer_revenue_12m, purpose: "Customer revenue for latest-data-anchored 12 months."}
      - {view: dbo.vw_historic_sales_volume, purpose: "Last-12-month agreement/customer/product sales, quantity, current price, revenue and COGS."}
      - {view: dbo.vw_historic_sales_revenue, purpose: "Historic agreement-product revenue with agreement price and Base-6 price."}
    pricing_analytics:
      - {view: dbo.vw_agreement_price_analysis, purpose: "Agreement-product contract price, class of trade, historic quantity, revenue and ASP."}
      - {view: dbo.vw_discount_behaviour_agent, purpose: "Customer-product discount versus list with cost and discount tier."}
      - {view: dbo.vw_price_inversion, purpose: "Product/class-of-trade realized price inversion and misalignment."}
      - {view: dbo.vw_pricing_anomaly, purpose: "Agreement-product price outlier detection using peer mean, standard deviation and z-score."}
      - {view: dbo.vw_pricing_power_inference, purpose: "Product pricing power ranking and tier using premium, discount, stability and market share."}
      - {view: dbo.vw_new_launch_discount_analysis, purpose: "New-launch proxy discount analysis using product creation date."}
      - {view: dbo.vw_structural_pricing_risk, purpose: "Structural pricing risk classification and reasons."}
      - {view: dbo.vw_money_on_the_table, purpose: "Aggregated recoverable value by leakage source."}
      - {view: dbo.vw_money_on_the_table_detail, purpose: "Product/agreement/distributor-level leakage components."}
    penetration_and_compliance:
      - {view: dbo.vw_under_penetration, purpose: "Agreement-product penetration status based on 12-month purchases versus agreement average."}
      - {view: dbo.vw_account_family_peer_penetration_agent, purpose: "Account product-family share versus class-of-trade and channel peers."}
      - {view: dbo.vw_AgentView_ComplianceShortfall_ByProduct, purpose: "Product-level expected versus actual revenue and compliance."}
      - {view: dbo.vw_agentview_compliance_shortfall_byproduct, purpose: "Expanded product compliance including quantity basis, claims-only products and shortfall contribution."}
      - {view: dbo.vw_AgentView_Customer_Contract_Performance_Gap, purpose: "Agreement/customer expected-to-date performance gap and severity."}
    competitor_market:
      - {view: dbo.vw_competitor_manufacturer, purpose: "Recent market manufacturers."}
      - {view: dbo.vw_competitor_products, purpose: "Competitor product catalog from Clarivate."}
      - {view: dbo.vw_competitor_products_price, purpose: "Recent competitor average ASP."}
      - {view: dbo.vw_product_competitor_discount_analysis, purpose: "Convatec product base/realized price versus Clarivate competitor ASP."}
    ml_pricing:
      - {view: ml_pricing.vw_ml_agreement_segmentation, purpose: "Agreement segmentation by franchise, COT, commitment and revenue band."}
      - {view: ml_pricing.vw_ml_agreement_segmentkey, purpose: "Segment key and dense-ranked segment identifier."}
      - {view: ml_pricing.vw_ml_agreement_historical_QTY, purpose: "Agreement-product 12-month and 3-month historical EA quantity."}
      - {view: ml_pricing.vw_ipp_ml_pricing_rawdata, purpose: "Agreement-product training/analytics dataset combining price, product, segment, claims and price-list inputs."}

  stored_procedures:
    - {procedure: dbo.usp_CPQ_DiscountComparison, purpose: "Compare a current proposal's product discounts with comparable historical agreements in matched segments."}
    - {procedure: dbo.usp_CPQ_Prompt_DiscountComparison, purpose: "Prompt-oriented discount comparison returning proposal, agreement and product-level result sets."}
    - {procedure: dbo.usp_CPQ_Prompt_MarginAccretive, purpose: "Compare current deal gross margin with matched-segment benchmark and classify as accretive, dilutive or neutral."}
    - {procedure: dbo.usp_CPQ_WalkAwayPrice, purpose: "Calculate product-level median benchmark prices and proposal walk-away revenue."}
    - {procedure: dbo.usp_Segmentation_DynamicCohort, purpose: "Build matched cohorts, price percentiles, corridor, target price and elasticity-adjusted target."}
    - {procedure: dbo.usp_agreement_membership_revenue, purpose: "Agreement membership revenue filtered by franchise and class of trade."}
    - {procedure: dbo.usp_agreement_priceuom, purpose: "Agreement product price in EA/UOM with 12-month quantity, revenue and product cost."}
    - {procedure: dbo.usp_agreement_rebate_admin_fee, purpose: "Agreement rebate and admin-fee percentages."}
    - {procedure: dbo.usp_customer_selection, purpose: "Customer selection for agreement, date, customer and franchise inputs."}
    - {procedure: dbo.usp_historic_sales_revenue, purpose: "Historic product quantity and agreement revenue with Base-6 and cost references."}

  # ==========================================
  # SEMANTIC GROUNDING RULES
  # ==========================================
  semantic_rules:
    - id: CURRENT_DIMENSION_ROWS
      rule: "For current agreement, customer, membership or product attributes, apply IS_CURRENT = 'Y' when that column exists and the prompt does not explicitly request history."

    - id: CLAIMS_REVENUE
      rule: "Map business revenue from claims to CLAIM_SUB_TOTAL_2 when following the documented Gold views and procedures. Do not replace it with CLAIM_TOTAL_AMOUNT or CLAIM_NET_PRICE unless the selected documented object explicitly does so."

    - id: CLAIM_CATEGORY_C
      rule: "For actual-sales and revenue calculations, exclude category C using ISNULL(CLAIM_CATEGORY,'') <> 'C' when the selected documented metric/view applies that rule. Category C is handled separately as resubmitted chargeback in specific leakage views."

    - id: POSTED_CLAIMS
      rule: "When the question requests posted or finalized actuals, use CLAIM_POSTING_STATUS = '2' where documented. Do not assume every view applies this filter."

    - id: LATEST_DATA_ANCHOR
      rule: "For last-12-month claims analytics, prefer MAX(CLAIM_PRICING_DT) as the as-of anchor when the documented view/procedure does so, rather than GETDATE(), because claim data may lag calendar time."

    - id: AGREEMENT_PRICE
      rule: "Map agreement/contract product price to fact_agreement_item.AGREEMENT_DERIVED_EA_AMOUNT with CONDITION_TYPE = 'ZBPR'. Do not use CLAIM_NET_PRICE as agreement price."

    - id: PRICE_ARCHITECTURE
      rule: "Map list price to condition ZBIP and PROD_DERIVED_EA_LIST_PRICE; map base price to condition ZBBP and PROD_DERIVED_EA_BASE_PRICE; map Base-6 price through dbo.vw_base6_price or the documented 'BASE LEVEL 6' ZBPR logic."

    - id: MEMBERSHIP_BRIDGE
      rule: "To resolve an agreement to end customers, use ZBGP agreement items, join AgreementItem.CUSTOMER_NUM to Membership.TRADE_ORG, then Membership.CUSTOMER_NUM to Customer.CUSTOMER_NUM."

    - id: CLASS_OF_TRADE
      rule: "Agreement-eligible COT is fact_agreement_item.AGREEMENT_CONDITION_GROUP_1 where CONDITION_TYPE='ZBCT'. Membership COT is dim_membership.MEM_CLASS_OF_TRADE. Customer condition group is dim_customer.CUSTOMER_CONDITION_GROUP_1. Do not treat these as interchangeable without selecting the documented context."

    - id: PRODUCT_HIERARCHY
      rule: "Interpret franchise/product family as PROD_MAJOR_GRP_CD or PROD_MAJOR_GRP_DESC; then product group, subgroup and detail group in that order. Preserve code versus description."

    - id: COST_SELECTION
      rule: "Select product cost using documented latest fiscal/current-period logic and, when claim-level margin is requested, include valuation area/plant in the join where documented."

    - id: LOGICAL_KEYS
      rule: "AGREEMENT_NUM, CUSTOMER_NUM and PROD_NUM are often stored as character data with leading zeros. Apply TRIM/TRY_CAST/leading-zero normalization only when the selected documented view or join requires it."

    - id: DELETED_AGREEMENT_ITEMS
      rule: "For active commercial agreement-item logic, exclude rows where AGREEMENT_DEL_IND = 'X' when the documented query does so."

    - id: NO_HALLUCINATION
      rule: "If a user requests an undocumented object, attribute, identifier, relationship, metric, threshold or code meaning, respond that it is not documented in the supplied Gold Layer materials."

  ambiguity_resolution:
    revenue:
      default: "CLAIM_SUB_TOTAL_2 under the selected documented claims filters"
      ask_or_disambiguate_when: ["gross revenue", "net revenue", "sell-through value", "normalized revenue", "market revenue"]
    price:
      possible_meanings:
        - {term: "agreement price", mapping: "fact_agreement_item.AGREEMENT_DERIVED_EA_AMOUNT with ZBPR"}
        - {term: "realized price or ASP", mapping: "SUM(CLAIM_SUB_TOTAL_2)/SUM(CLAIM_DERIVED_EA_QTY)"}
        - {term: "list price", mapping: "dim_price_list.PROD_DERIVED_EA_LIST_PRICE with ZBIP"}
        - {term: "base price", mapping: "dim_price_list.PROD_DERIVED_EA_BASE_PRICE with ZBBP"}
        - {term: "Base-6 price", mapping: "dbo.vw_base6_price"}
    customer:
      possible_roles:
        - {term: "bill-to", mapping: "fact_claims.CLAIM_BILL_TO_CUSTOMER"}
        - {term: "ship-to", mapping: "fact_claims.CLAIM_SHIP_TO_CUSTOMER"}
        - {term: "trade org", mapping: "dim_membership.TRADE_ORG"}
        - {term: "agreement partner", mapping: "dim_agreement_partner.AGREEMENT_PARTNER_CUSTOMER_NUM"}

  natural_language_examples:
    - question: "What is the agreement price for each product?"
      mapping:
        entity: AgreementItem
        fields: [AGREEMENT_NUM, AGREEMENT_PROD_NUM, AGREEMENT_DERIVED_EA_AMOUNT]
        filter: "CONDITION_TYPE = 'ZBPR'"

    - question: "What was revenue in the last 12 months by agreement and product?"
      mapping:
        entity: Claim
        group_by: [CLAIM_FINALISED_AGREEMENT, CLAIM_PROD_NUM]
        metric: "SUM(CLAIM_SUB_TOTAL_2)"
        filters: ["CLAIM_POSTING_STATUS = '2'", "ISNULL(CLAIM_CATEGORY,'') <> 'C'", "latest-data-anchored 12-month window"]

    - question: "Where is this account underpenetrated by product family?"
      mapping:
        preferred_view: dbo.vw_account_family_peer_penetration_agent
        account_field: CUSTOMER_NUM
        family_field: PRODUCT_FAMILY_NAME
        outputs: [ACCOUNT_FAMILY_SHARE_PCT, PEER_AVG_SHARE_PCT, SHARE_GAP_VS_PEERS, PENETRATION_FLAG, OPPORTUNITY_REVENUE_USD]

    - question: "Are we pricing consistently by customer type?"
      mapping:
        preferred_view: dbo.vw_customer_type_price_consistency_agent
        fields: [CUSTOMER_TYPE, PROD_NUM, CUSTOMER_COUNT, AVG_PRICE, MIN_PRICE, MAX_PRICE, STDEV_PRICE, PRICING_CONSISTENCY_FLAG]

    - question: "Is this deal margin accretive?"
      mapping:
        preferred_procedure: dbo.usp_CPQ_Prompt_MarginAccretive
        inputs: [AGREEMENT_NUM, NEW_FRANCHISE, NEW_COT, NEW_COMMITMENT]
        outputs: [DEAL_ASSESSMENT, CURRENT_MARGIN_PCT, BENCHMARK_MARGIN_PCT, MARGIN_DELTA_PCT, PEER_AGREEMENT_COUNT]

  documented_gaps_and_cautions:
    - "The Business_Definition sheet mentions dim_agreement_item, but no physical definition for dbo.dim_agreement_item is present in the GoldLayerTables sheet. Do not materialize it in generated SQL without additional evidence."
    - "Several view definitions reference additional objects not defined in the GoldLayerTables sheet, including xref_customer_sales_area, dim_class_of_trade, dim_distributor_discount, dim_sales_org, xref_sales_org and ml_pricing.lookup_revenueband. They may be used only through their documented view definitions unless their schemas are separately supplied."
    - "Cardinality and enforced PK/FK constraints are not documented. Relationship types in this ontology are semantic expectations based on documented joins."
    - "Some views use GETDATE() while others anchor windows to MAX(CLAIM_PRICING_DT). The Generative AI layer must preserve the chosen view's time-window semantics."
    - "Some legacy views calculate revenue or price differently. Prefer the most purpose-specific curated view and expose the exact formula used."
```

## Evidence Summary

This ontology was derived from the supplied Fabric Gold Layer workbook, including its Gold table dictionary, condition-code definitions, business-purpose mapping, key-column joins, sample queries, view definitions, and stored-procedure definitions. Physical structures not documented in those materials are deliberately marked as gaps rather than inferred.
