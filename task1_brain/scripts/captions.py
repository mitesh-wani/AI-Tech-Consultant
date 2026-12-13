import sqlite3

c = sqlite3.connect("brain.db")
for url, cap in c.execute("select image_url, caption from images where caption is not null limit 5"):
    print(url, "\n ", cap, "\n")
print("captioned:", c.execute("select count(*) from images where caption is not null").fetchone())