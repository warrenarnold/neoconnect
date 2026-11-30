FROM mcr.microsoft.com/dotnet/aspnet:8.0
WORKDIR /app
COPY app/ /app/
ENV NEOHUB_PERSIST_PATH=/config \
    ASPNETCORE_URLS=http://+:8080
EXPOSE 8080 3072
ENTRYPOINT ["dotnet", "/app/NeoHub.dll"]
