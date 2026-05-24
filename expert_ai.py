import os
import chromadb
from langchain_chroma import Chroma
from langchain_huggingface import HuggingFaceEmbeddings
from langchain_text_splitters import RecursiveCharacterTextSplitter
from langchain_core.documents import Document

class EcoExpert:
    def __init__(self, persist_directory="exports/chroma_db"):
        self.embeddings = HuggingFaceEmbeddings(model_name="all-MiniLM-L6-v2")
        self.client = chromadb.PersistentClient(path=persist_directory)
        self.db = Chroma(client=self.client, embedding_function=self.embeddings)

    def index_laws(self, text_content: str):
        """Index ecological laws and regulations."""
        splitter = RecursiveCharacterTextSplitter(chunk_size=1000, chunk_overlap=200)
        chunks = splitter.split_text(text_content)
        docs = [Document(page_content=t, metadata={"source": "KZ Eco Code"}) for t in chunks]
        self.db.add_documents(docs)

    def search_legal_context(self, query: str, k=3):
        """Find relevant legal articles for a given risk/issue."""
        try:
            results = self.db.similarity_search(query, k=k)
            return "\n".join([doc.page_content for doc in results])
        except:
            return "Legal context unavailable."

# Pre-index placeholder for Kazakhstan Eco-Code
KZ_ECO_CODE_SUMMARY = """
Статья 1. Основные понятия. Экологическая безопасность — состояние защищенности жизненно важных интересов человека...
Статья 12. Права и обязанности граждан в области охраны окружающей среды...
Статья 45. Экологическая экспертиза. Обязательность проведения для промышленных объектов...
Статья 89. Охрана атмосферного воздуха. Нормативы допустимых выбросов (ПДВ)...
Статья 120. Охрана водных объектов. Запрет на сброс неочищенных сточных вод...
Статья 210. Обращение с отходами. Требования к полигонам и обязательная переработка...
"""

expert = EcoExpert()
if not os.path.exists("exports/chroma_db"):
    expert.index_laws(KZ_ECO_CODE_SUMMARY)
