# Reconnect and fetch data from both tables where the column might be named "transaction_id"
import sqlite3

# Reconnect to the database
conn = sqlite3.connect("/home/m-kazim-haseeb/Python projects_01/stackex/users.db")
cursor = conn.cursor()

# Try to select the data from both tables and check if "transaction_id" exists
def get_transaction_id_data(table_name):
    cursor.execute(f'PRAGMA table_info("{table_name}");')
    columns = [col[1] for col in cursor.fetchall()]
    if 'transaction_id' in columns:
        cursor.execute(f'SELECT * FROM "{table_name}" LIMIT 5;')
        return columns, cursor.fetchall()
    return columns, None

shipping_label_info = get_transaction_id_data("shipping_label")
admin_shipping_label_info = get_transaction_id_data("admin_shipping_labels")

print(shipping_label_info, admin_shipping_label_info)
