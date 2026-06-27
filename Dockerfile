# Python'ning rasmiy, yengil versiyasini yuklab olamiz
FROM python:3.11-slim

# Konteyner ichida ishlash uchun papka yaratamiz
WORKDIR /app

# Avval faqat requirements.txt ni ko'chiramiz (keshlash tez ishlashi uchun)
COPY requirements.txt .

# Kutubxonalarni o'rnatamiz
RUN pip install --no-cache-dir -r requirements.txt

# Qolgan barcha fayllarni (main.py, db.sqlite va hokazo) ko'chiramiz
COPY . .

# Botni ishga tushirish komandasi
CMD ["python", "main.py"]