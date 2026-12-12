import sqlite3

c = sqlite3.connect("brain.db")
for row in c.execute("select url, error from pages where status='failed'"):
    print(row)