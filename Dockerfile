FROM maven:3.9.9-eclipse-temurin-17 AS build
WORKDIR /build
COPY pom.xml .
COPY src ./src
ENV MAVEN_OPTS="-Xmx384m"
RUN mvn -B -DskipTests package

FROM eclipse-temurin:17-jre
RUN groupadd -g 10001 app && useradd -u 10001 -g app -d /nonexistent -s /usr/sbin/nologin app
WORKDIR /app
COPY --from=build /build/target/cuidado-app-0.0.1-SNAPSHOT.jar /app/app.jar
USER 10001:10001
EXPOSE 8080
ENTRYPOINT ["java", "-jar", "/app/app.jar"]
