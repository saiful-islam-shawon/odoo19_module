{
    'name': 'Zencore Bookmark History',
    'version': '19.0.1.1.0',
    'summary': 'Recorded all history',
    'author': 'Zencore Limited',
    'category': 'Book',
    'license': 'LGPL-3',
    'depends': [
        'base',
        'stock',
        'contacts',
        'mail',
        'systech_publications',
        'amarsoft_sms',
    ],
    'data': [
        # security
        'security/ir.model.access.csv',
        # data — SMS templates that reference zc.bookmark.history
        'data/sms_template_data.xml',
        # views
        'views/zc_bookmark_history_view.xml',
        # menu
        'views/menu.xml',
    ],
    'assets': {
        'web.assets_backend': [
            'zencore_bookmark_history/static/src/css/style.css',
        ],
    },
    'application': True,
    'installable': True,
    'auto_install': False,
}
