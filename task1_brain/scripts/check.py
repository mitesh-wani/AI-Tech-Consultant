import sqlite3
import chromadb

c = sqlite3.connect("brain.db")
print("pages:", c.execute("select status, count(*) from pages group by status").fetchall())
print("articles:", c.execute("select kind, count(*) from articles group by kind").fetchall())
print("images total:", c.execute("select count(*) from images").fetchone())
print("chunks in sqlite:", c.execute("select count(*) from chunks").fetchone())

client = chromadb.PersistentClient(path="data/chroma")
for col in client.list_collections():
    name = col if isinstance(col, str) else col.name
    print("chroma", name, client.get_collection(name).count())
