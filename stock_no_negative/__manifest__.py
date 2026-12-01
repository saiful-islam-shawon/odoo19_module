{
    "name": "Stock Disallow Negative",
    "version": "19.0.0.0.0",
    "category": "Fakir Techonology",
    "license": "AGPL-3",
    "summary": "Disallow negative stock levels by default",
    "author": "Zencore Solution Limited",
    "depends": ["stock", "sale", "purchase", "account"],
    "data": [
        "views/product_product_views.xml",
        "views/stock_location_views.xml",
        "views/partner_balance_views.xml",
    ],
    "installable": True,
}