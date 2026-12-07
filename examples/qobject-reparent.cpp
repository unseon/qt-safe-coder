#include <QObject>
#include <QPointer>

#include <iostream>

int main()
{
    QPointer<QObject> detached;
    QPointer<QObject> detachedLeaf;
    {
        QObject oldParent;
        detached = new QObject(&oldParent);
        detachedLeaf = new QObject(detached.data());
        detached->setParent(nullptr);
    }
    if (!detached || !detachedLeaf || detached->parent() != nullptr)
        return 1;
    std::cout << "Detach: both objects survived destruction of the old parent\n";
    delete detached.data();
    if (detached || detachedLeaf)
        return 1;

    QPointer<QObject> moved;
    QPointer<QObject> movedLeaf;
    {
        QObject newParent;
        {
            QObject oldParent;
            moved = new QObject(&oldParent);
            movedLeaf = new QObject(moved.data());
            moved->setParent(&newParent);
        }
        if (!moved || !movedLeaf || moved->parent() != &newParent)
            return 1;
        std::cout << "Reparent: both objects survived destruction of the old parent\n";
    }
    if (moved || movedLeaf)
        return 1;
    std::cout << "Reparent: both objects were destroyed with the new parent\n";
}
